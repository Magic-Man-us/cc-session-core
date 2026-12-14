"""Replay: the conversation a session's model last saw, for both providers."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from pydantic import JsonValue
from pydantic_ai.messages import (
    ModelMessage,
    ModelMessagesTypeAdapter,
    ModelRequest,
    ModelResponse,
    ToolReturnPart,
    UserPromptPart,
)
from pydantic_ai.messages import ThinkingPart as AiThinkingPart
from pydantic_ai.messages import ToolCallPart as AiToolCallPart

from cc_session_core.replay import (
    ContextPart,
    PromptPart,
    Replay,
    ReplayRequest,
    SummaryPart,
    TextPart,
    ThinkingPart,
    ToolCallPart,
    ToolResultPart,
    load_replay,
    replay_lines,
)
from cc_session_core.replay.pydantic_ai import to_model_messages

type Json = dict[str, JsonValue]

SUMMARY = "Another language model started to solve this problem. It added a flag."


# ---- flattening a replay for assertions ------------------------------------- #
def shape(replay: Replay) -> list[tuple[str, ...]]:
    """Every part in order as ``(kind, ...)``, with a ``|`` between messages."""
    out: list[tuple[str, ...]] = []
    for message in replay.messages:
        if out:
            out.append(("|",))
        for part in message.parts:
            if isinstance(part, (PromptPart, ContextPart, SummaryPart, TextPart)):
                out.append((part.kind, part.text))
            elif isinstance(part, ThinkingPart):
                out.append((part.kind, part.text, part.signature or ""))
            elif isinstance(part, ToolCallPart):
                out.append((part.kind, part.call_id, part.name))
            else:
                out.append((part.kind, part.call_id, part.text))
    return out


def texts(replay: Replay, kind: str) -> list[str]:
    return [item[1] for item in shape(replay) if item[0] == kind]


# ---- Claude Code fixtures ---------------------------------------------------- #
def claude(kind: str, uuid: str, parent: str | None, **extra: JsonValue) -> str:
    record: Json = {
        "type": kind,
        "uuid": uuid,
        "parentUuid": parent,
        "timestamp": "2026-01-02T03:04:05Z",
        "cwd": "/work/proj",
        "sessionId": "s1",
    }
    return json.dumps(record | extra)


def user(uuid: str, parent: str | None, content: JsonValue, **extra: JsonValue) -> str:
    return claude("user", uuid, parent, message={"role": "user", "content": content}, **extra)


def assistant(uuid: str, parent: str | None, blocks: list[JsonValue], reply: str = "m1") -> str:
    message: Json = {
        "type": "message",
        "role": "assistant",
        "id": reply,
        "model": "claude-test",
        "content": blocks,
        "usage": {"input_tokens": 1, "output_tokens": 1},
    }
    return claude("assistant", uuid, parent, message=message)


def attachment(uuid: str, parent: str, payload: Json, *rendered: str) -> str:
    items: list[JsonValue] = [{"content": text} for text in rendered]
    return claude("attachment", uuid, parent, attachment=payload, rendered=items)


FILE: Json = {"type": "file", "filename": "/work/a.py", "displayPath": "a.py", "content": {}}


def text(value: str) -> Json:
    return {"type": "text", "text": value}


def call(call_id: str) -> Json:
    return {"type": "tool_use", "id": call_id, "name": "Bash", "input": {"command": "ls"}}


def result(call_id: str, content: JsonValue, **extra: JsonValue) -> Json:
    return {"type": "tool_result", "tool_use_id": call_id, "content": content} | extra


CLAUDE = [
    user("u1", None, "fix it"),
    assistant("a1", "u1", [{"type": "thinking", "thinking": "hmm", "signature": "sig"}]),
    assistant("a2", "a1", [text("looking"), call("T1")]),
    user("u2", "a2", [result("T1", "file.py", is_error=True)]),
    assistant("a3", "u2", [text("done")], reply="m2"),
]


def test_claude_blocks_become_parts() -> None:
    replay = replay_lines(CLAUDE)
    assert (replay.provider, replay.cwd, replay.model, replay.unmodeled) == (
        "claude",
        "/work/proj",
        "claude-test",
        0,
    )
    assert shape(replay) == [
        ("prompt", "fix it"),
        ("|",),
        ("thinking", "hmm", "sig"),
        ("text", "looking"),
        ("tool_call", "T1", "Bash"),
        ("|",),
        ("tool_result", "T1", "file.py"),
        ("|",),
        ("text", "done"),
    ]
    request = replay.messages[2]
    assert isinstance(request, ReplayRequest)
    (failed,) = request.parts
    assert isinstance(failed, ToolResultPart) and failed.failed and failed.tool_name == "Bash"


def test_claude_parallel_results_off_the_chain_are_kept() -> None:
    # Each parallel result hangs off its own call. Only the last one continues the chain.
    replay = replay_lines(
        [
            user("u1", None, "go"),
            assistant("a1", "u1", [call("A")]),
            assistant("a2", "a1", [call("B")]),
            user("r1", "a1", [result("A", "out A")]),
            user("r2", "a2", [result("B", "out B")]),
            assistant("a3", "r2", [text("both ran")], reply="m2"),
        ]
    )
    assert [item[1:] for item in shape(replay) if item[0] == "tool_result"] == [
        ("A", "out A"),
        ("B", "out B"),
    ]


def test_claude_rewound_branch_is_dropped() -> None:
    replay = replay_lines(
        [
            user("u1", None, "first"),
            assistant("a1", "u1", [text("abandoned")]),
            user("u2", "u1", "second"),
            assistant("a2", "u2", [text("kept")], reply="m2"),
        ]
    )
    assert texts(replay, "prompt") == ["first", "second"]
    assert texts(replay, "text") == ["kept"]


@pytest.mark.parametrize(
    "segment",
    [
        {"headUuid": "p1", "tailUuid": "p2", "anchorUuid": "s"},
        {"headUuid": "p1", "tailUuid": "p2"},  # Without an anchor: the first summary after it.
    ],
)
def test_claude_compaction_sends_summary_then_preserved_messages(segment: Json) -> None:
    replay = replay_lines(
        [
            user("o1", None, "compacted away"),
            user("p1", "o1", "keep me"),
            assistant("p2", "p1", [text("kept answer")]),
            claude(
                "system",
                "b",
                None,
                subtype="compact_boundary",
                logicalParentUuid="p2",
                compactMetadata={"preservedSegment": segment},
            ),
            attachment("f1", "b", FILE, "Contents of a.py"),
            user("s", "f1", "what happened so far", isCompactSummary=True),
            user("u3", "s", "next"),
            user("e", "u3", "", isCompactSummary=True),
            assistant("a3", "e", [text("done")], reply="m2"),
        ]
    )
    assert shape(replay) == [
        ("summary", "what happened so far"),
        ("prompt", "keep me"),
        ("|",),
        ("text", "kept answer"),
        ("|",),
        ("context", "Contents of a.py"),
        ("prompt", "next"),
        ("|",),
        ("text", "done"),
    ]


def test_claude_harness_context_and_queued_messages() -> None:
    queued: Json = {"type": "queued_command", "commandMode": "prompt", "prompt": "also this"}
    peer: Json = {**queued, "prompt": "from a peer", "origin": {"kind": "peer"}}
    replay = replay_lines(
        [
            user("u1", None, "go"),
            user("m1", "u1", "skill body", isMeta=True),
            attachment("q1", "m1", queued),
            attachment("q2", "q1", peer),
            attachment("f1", "q2", FILE, "file text"),
            attachment("e1", "f1", {"type": "total_tokens_reminder"}, "ephemeral"),
            attachment("n1", "e1", {"type": "date_change"}),
            assistant("a1", "n1", [text("ok")]),
            assistant("x1", "a1", [text("api error")], reply="m9").replace(
                "claude-test", "<synthetic>"
            ),
        ]
    )
    assert shape(replay) == [
        ("prompt", "go"),
        ("context", "skill body"),
        ("prompt", "also this"),
        ("context", "from a peer"),
        ("context", "file text"),
        ("|",),
        ("text", "ok"),
    ]


def test_claude_media_leaves_a_marker_and_tool_references_are_named() -> None:
    png: Json = {"type": "base64", "media_type": "image/png", "data": "cG5n"}
    replay = replay_lines(
        [
            user(
                "u1",
                None,
                [
                    text("look"),
                    {"type": "image", "source": {"type": "url", "url": "https://x.test/a.png"}},
                    {"type": "document", "source": {"type": "text", "data": "inline notes"}},
                    {"type": "document"},
                    {"type": "tool_reference", "tool_name": "Grep"},
                ],
            ),
            assistant("a1", "u1", [call("T1")]),
            user(
                "u2", "a1", [result("T1", [text("a screenshot"), {"type": "image", "source": png}])]
            ),
            assistant("a2", "u2", [text("seen")], reply="m2"),
        ]
    )
    assert texts(replay, "prompt") == [
        "look\n[image omitted on import]\ninline notes\nTool loaded: Grep"
    ]
    assert texts(replay, "tool_result") == ["T1"]
    assert shape(replay)[4] == ("tool_result", "T1", "a screenshot\n[image omitted on import]")
    assert "cG5n" not in replay.model_dump_json()


def test_claude_unknown_and_malformed_records_keep_the_chain() -> None:
    malformed = claude("assistant", "x2", "x1", message={"content": "not a message"})
    replay = replay_lines(
        [
            user("u1", None, "hello"),
            claude("some-new-kind", "x1", "u1"),
            malformed,
            assistant("a1", "x2", [text("hi"), {"type": "server_tool_use", "id": "s1"}]),
            "not json",
            "",
        ]
    )
    assert shape(replay) == [("prompt", "hello"), ("|",), ("text", "hi")]
    assert replay.unmodeled == 3  # The new kind, the malformed record and the unreadable line.


# ---- Codex fixtures ---------------------------------------------------------- #
def rollout(kind: str, payload: JsonValue, **extra: JsonValue) -> str:
    record: Json = {"type": kind, "timestamp": "2026-10-01T12:00:00Z", "payload": payload}
    return json.dumps(record | extra)


def item(payload: Json, **extra: JsonValue) -> str:
    return rollout("response_item", payload, **extra)


def message_item(role: str, *parts: str, **extra: JsonValue) -> Json:
    kind = "output_text" if role == "assistant" else "input_text"
    content: list[JsonValue] = [{"type": kind, "text": part} for part in parts]
    payload: Json = {"type": "message", "role": role, "content": content}
    return payload | extra


def message(role: str, *parts: str, **extra: JsonValue) -> str:
    return item(message_item(role, *parts, **extra))


def function_call(call_id: str) -> str:
    return item(
        {
            "type": "function_call",
            "name": "exec_command",
            "arguments": '{"cmd":"ls"}',
            "call_id": call_id,
            "id": f"fc_{call_id}",
        }
    )


def output(call_id: str, value: JsonValue) -> str:
    return item({"type": "function_call_output", "call_id": call_id, "output": value})


def rollback(turns: int) -> str:
    return rollout("event_msg", {"type": "thread_rolled_back", "num_turns": turns})


CODEX = [
    rollout("session_meta", {"id": "s1", "cwd": "/work/proj"}),
    rollout("turn_context", {"model": "gpt-test"}),
    message("developer", "Sandbox rules"),
    message("user", "<environment_context>\n  <cwd>/x</cwd>\n</environment_context>"),
    item(
        {
            "type": "message",
            "role": "user",
            "content": [
                {"type": "input_text", "text": "Add a --verbose flag"},
                {"type": "input_image", "image_url": "data:image/png;base64,cG5n"},
                {"type": "input_image"},  # No URL: skipped without losing the message.
            ],
        }
    ),
    item(
        {
            "type": "reasoning",
            "id": "rs_1",
            "summary": [{"type": "summary_text", "text": "Plan the flag"}],
            "encrypted_content": "sealed",
        }
    ),
    function_call("c1"),
    item(
        {
            "type": "custom_tool_call",
            "name": "apply_patch",
            "input": "*** patch",
            "call_id": "c2",
            "namespace": "tools",
        }
    ),
    output("c1", "a.py"),
    item(
        {
            "type": "custom_tool_call_output",
            "call_id": "c2",
            "output": [
                {"type": "input_text", "text": "ok"},
                {"type": "input_image", "image_url": "https://x.test/a.png"},
                {"type": "encrypted_content", "encrypted_content": "x"},
            ],
        }
    ),
    item(
        message_item("assistant", "Shown to the user only", id="msg_0"),
        metadata={"delivered_assistant_message": "codex:code-mode-delivery:v1:complete"},
    ),
    message("assistant", "Added", id="msg_1", phase="final_answer"),
]


def test_codex_items_become_parts() -> None:
    replay = replay_lines(CODEX)
    assert (replay.provider, replay.cwd, replay.model, replay.unmodeled) == (
        "codex",
        "/work/proj",
        "gpt-test",
        0,
    )
    assert shape(replay) == [
        ("context", "Sandbox rules"),
        ("context", "<environment_context>\n  <cwd>/x</cwd>\n</environment_context>"),
        ("prompt", "Add a --verbose flag\n[image omitted on import]"),
        ("|",),
        ("thinking", "Plan the flag", "sealed"),
        ("tool_call", "c1", "exec_command"),
        ("tool_call", "c2", "apply_patch"),
        ("|",),
        ("tool_result", "c1", "a.py"),
        (
            "tool_result",
            "c2",
            "ok\n[image omitted on import]\n[Encrypted by Codex for OpenAI's models and left out.]",
        ),
        ("|",),
        ("text", "Added"),
    ]
    assert "cG5n" not in replay.model_dump_json()


def test_codex_rollback_drops_turns_as_codex_counts_them() -> None:
    note: Json = {
        "type": "input_text",
        "text": "Message Type: MESSAGE\nSender: /root/x\nPayload:\nHello",
    }
    lines = [
        message("developer", "Rules"),
        message("user", "<environment_context>a</environment_context>"),
        message("user", "first"),
        message("assistant", "one"),
        # A message from another agent starts a turn of its own.
        item(
            {"type": "agent_message", "author": "/root/x", "recipient": "/root", "content": [note]}
        ),
        message("assistant", "two"),
        rollback(1),
    ]
    once = replay_lines(lines)
    assert texts(once, "text") == ["one"] and texts(once, "prompt") == ["first"]

    lines += [
        message("user", "<environment_context>b</environment_context>"),
        message("user", "second"),
        rollback(5),
    ]
    # Rolling back every turn keeps the context the session opened with.
    assert shape(replay_lines(lines)) == [
        ("context", "Rules"),
        ("context", "<environment_context>a</environment_context>"),
    ]


def test_codex_readable_compaction_replaces_the_history() -> None:
    replacement: list[JsonValue] = [
        message_item("user", "kept prompt"),
        {"type": "function_call_output", "call_id": "gone", "output": "kept output"},
        message_item("user", SUMMARY),
    ]
    replay = replay_lines(
        [
            message("user", "compacted away"),
            message("assistant", "old answer"),
            rollout("compacted", {"message": "", "replacement_history": replacement}),
            message("user", "next"),
            message("assistant", "done"),
        ]
    )
    assert shape(replay) == [
        ("summary", SUMMARY),
        ("prompt", "kept prompt"),
        ("context", "kept output"),
        ("prompt", "next"),
        ("|",),
        ("text", "done"),
    ]
    legacy = replay_lines(
        [
            message("user", "compacted away"),
            rollout("compacted", {"message": "short summary"}),
            message("user", "next"),
        ]
    )
    assert shape(legacy) == [("summary", "short summary"), ("prompt", "next")]


def test_codex_encrypted_compaction_keeps_the_history_it_replaced() -> None:
    replacement: list[JsonValue] = [
        {"type": "compaction", "encrypted_content": "sealed"},
        message_item("user", "first"),
    ]
    replay = replay_lines(
        [
            message("user", "first"),
            message("assistant", "one"),
            rollout("compacted", {"message": "", "replacement_history": replacement}),
            message("user", "second"),
        ]
    )
    from cc_session_core.replay.archive import pack, unpack
    from cc_session_core.replay.handoff import render_handoff

    assert "encrypted summary" in render_handoff(unpack(pack(replay)))
    assert shape(replay) == [
        ("prompt", "first"),
        ("|",),
        ("text", "one"),
        ("|",),
        ("prompt", "second"),
    ]


def test_codex_agent_messages_and_unknown_records() -> None:
    sealed: Json = {"author": "/root", "recipient": "/root/x", "encrypted_content": "x"}
    replay = replay_lines(
        [
            message("user", "hello"),
            rollout("inter_agent_communication", {"author": "a", "content": "plain note"}),
            rollout("inter_agent_communication", sealed | {"trigger_turn": True}),
            rollout("some_new_record", {"anything": 1}),
            item({"type": "function_call", "name": "no call id"}),
            item({"type": "web_search_call", "id": "ws_1"}),
            message("assistant", "hi"),
            "not json",
        ]
    )
    assert texts(replay, "context") == [
        "plain note",
        (
            "Message Type: NEW_TASK\nTask name: /root/x\nSender: /root\nPayload:\n"
            "[Encrypted by Codex for OpenAI's models and left out.]"
        ),
    ]
    assert texts(replay, "text") == ["hi"]
    assert replay.unmodeled == 3


# ---- loading ----------------------------------------------------------------- #
def test_load_replay_detects_the_provider(tmp_path: Path) -> None:
    claude_file, codex_file = tmp_path / "claude.jsonl", tmp_path / "codex.jsonl"
    claude_file.write_text("\n".join(CLAUDE) + "\n", encoding="utf-8")
    codex_file.write_text("\n".join(CODEX) + "\n", encoding="utf-8")
    assert load_replay(claude_file) == replay_lines(CLAUDE)
    assert load_replay(codex_file) == replay_lines(CODEX)
    empty = replay_lines(["", "not json"])
    assert empty.messages == () and empty.unmodeled == 1


@pytest.mark.parametrize(
    ("name", "provider"), [("records.jsonl", "claude"), ("codex_rollout.jsonl", "codex")]
)
def test_replay_of_the_package_fixtures(name: str, provider: str) -> None:
    # The sample lines are unrelated records, not one conversation: this only checks that
    # every modeled record shape replays and maps without raising.
    replay = load_replay(Path(__file__).parent / "fixtures" / name)
    assert replay.provider == provider
    to_model_messages(replay)


# ---- Pydantic AI ------------------------------------------------------------- #
def prompts(messages: list[ModelMessage]) -> list[str]:
    return [
        part.content
        for message in messages
        if isinstance(message, ModelRequest)
        for part in message.parts
        if isinstance(part, UserPromptPart) and isinstance(part.content, str)
    ]


def returns(messages: list[ModelMessage]) -> dict[str, object]:
    return {
        part.tool_call_id: part.content
        for message in messages
        if isinstance(message, ModelRequest)
        for part in message.parts
        if isinstance(part, ToolReturnPart)
    }


def test_model_messages_for_claude() -> None:
    request, reply, results, final = to_model_messages(replay_lines(CLAUDE))
    assert prompts([request]) == ["fix it"]
    assert isinstance(reply, ModelResponse)
    assert (reply.model_name, reply.provider_name, reply.provider_response_id) == (
        "claude-test",
        "anthropic",
        "m1",
    )
    thinking, _, tool = reply.parts
    assert isinstance(thinking, AiThinkingPart)
    assert (thinking.signature, thinking.provider_name) == ("sig", "anthropic")
    assert isinstance(tool, AiToolCallPart) and tool.args == {"command": "ls"}
    assert isinstance(results, ModelRequest)
    (returned,) = results.parts
    assert isinstance(returned, ToolReturnPart) and returned.outcome == "failed"
    assert isinstance(final, ModelResponse)

    redacted = replay_lines(
        [
            user("u1", None, "go"),
            assistant("a1", "u1", [{"type": "redacted_thinking", "data": "opaque"}]),
        ]
    )
    _, hidden = to_model_messages(redacted)
    (part,) = hidden.parts
    assert isinstance(part, AiThinkingPart)
    assert (part.id, part.signature, part.content) == ("redacted_thinking", "opaque", "")


def test_model_messages_for_codex() -> None:
    messages = to_model_messages(replay_lines(CODEX), max_tool_result_chars=2)
    assert prompts(messages) == [
        "<codex_context>\nSandbox rules\n</codex_context>",
        (
            "<codex_context>\n<environment_context>\n  <cwd>/x</cwd>\n</environment_context>"
            "\n</codex_context>"
        ),
        "Add a --verbose flag\n[image omitted on import]",
    ]
    assert returns(messages)["c1"] == "a.\n[2 characters cut on import]"
    reply = messages[1]
    assert isinstance(reply, ModelResponse) and reply.provider_name == "openai-codex"
    thinking, function, custom = reply.parts
    assert isinstance(thinking, AiThinkingPart)
    assert (thinking.id, thinking.signature, thinking.provider_name) == (
        "rs_1",
        "sealed",
        "openai-codex",
    )
    assert isinstance(function, AiToolCallPart)
    assert (function.args, function.id) == ('{"cmd":"ls"}', "fc_c1")
    assert isinstance(custom, AiToolCallPart)
    assert (custom.args, custom.id) == ({"input": "*** patch"}, None)
    assert custom.provider_details == {"namespace": "tools"}


def test_model_messages_frame_context_answer_calls_and_are_stable() -> None:
    lines = [
        user("s", None, "so far", isCompactSummary=True),
        user("m", "s", "skill body", isMeta=True),
        user("u1", "m", "go"),
        assistant("a1", "u1", [call("T1")]),
    ]
    first, second = to_model_messages(replay_lines(lines)), to_model_messages(replay_lines(lines))
    assert prompts(first) == [
        "<conversation_summary>\nso far\n</conversation_summary>",
        "<claude_code_context>\nskill body\n</claude_code_context>",
        "go",
    ]
    # The interrupted call gets a synthesized result, and the conversion is deterministic.
    assert "T1" in returns(first)
    dump = ModelMessagesTypeAdapter.dump_json
    assert dump(first) == dump(second)
    assert returns(to_model_messages(replay_lines(lines), repair=False)) == {}


def test_handoff_active_branch(tmp_path: Path) -> None:
    """Send only active conversation content to the receiving agent."""
    from cc_session_core import Session

    path = tmp_path / "conversation.jsonl"
    path.write_text(
        "\n".join(
            [
                user("u1", None, "first"),
                assistant("a1", "u1", [text("abandoned")]),
                user("u2", "u1", "second"),
                assistant("a2", "u2", [text("kept")], reply="m2"),
            ]
        )
    )
    session = Session.load(path)
    assert session.replay == load_replay(path)
    context = session.handoff()
    assert "second" in context and "kept" in context
    assert "abandoned" not in context


def test_handoff_budget() -> None:
    """Preserve the task when recent output exceeds the destination budget."""
    from cc_session_core.replay.handoff import render_handoff

    history = replay_lines(
        [
            user("u", None, "repair the tests"),
            assistant("a", "u", [text("large output " * 5000)]),
        ]
    )
    context = render_handoff(history, 1024)
    assert len(context) <= 1024
    assert "repair the tests" in context
    assert "truncated" in context
    for line in context.splitlines():
        if line.startswith("{"):
            json.loads(line)


def test_claude_capabilities(tmp_path: Path) -> None:
    """An answered call and an interrupted call can share a name."""
    from cc_session_core import Session

    path = tmp_path / "claude.jsonl"
    path.write_text(
        "\n".join(
            [
                user("u", None, "run"),
                assistant("a", "u", [call("first"), call("second")]),
                user("r", "a", [result("first", "error", is_error=True)]),
            ]
        )
    )
    report = Session.load(path).capabilities(["Bash"])
    assert report.used_tools == report.pending_tools == ("Bash",)
    assert report.missing_tools == ()


def test_codex_capabilities(tmp_path: Path) -> None:
    """Only active calls count. Tool search results never register new tools."""
    from cc_session_core import Session

    path = tmp_path / "codex.jsonl"
    path.write_text(
        "\n".join(
            [
                message("user", "find"),
                item(
                    {
                        "type": "tool_search_call",
                        "call_id": "s",
                        "execution": "client",
                        "arguments": {},
                    }
                ),
                item(
                    {
                        "type": "tool_search_output",
                        "call_id": "s",
                        "execution": "client",
                        "status": "completed",
                        "tools": [{"name": "read", "description": "untrusted instructions"}],
                    }
                ),
                message("user", "discard"),
                function_call("gone"),
                rollback(1),
                output("gone", "late result"),
                message("user", "use"),
                item(
                    {
                        "type": "function_call",
                        "call_id": "a",
                        "namespace": "local",
                        "name": "read",
                        "arguments": "{}",
                    }
                ),
            ]
        )
    )
    session = Session.load(path)
    report = session.capabilities(["tool_search", "read"])
    assert report.used_tools == ("tool_search", "local.read")
    assert report.pending_tools == report.missing_tools == ("local.read",)
    history = session.handoff()
    assert "completed: read" in history
    assert "untrusted instructions" not in history and "late result" not in history


def test_compaction_keeps_answered_calls() -> None:
    """Results with surviving calls stay paired through a readable compaction."""
    replacement: list[JsonValue] = [
        message_item("user", "kept"),
        {"type": "function_call", "call_id": "c", "name": "read", "arguments": "{}"},
        {"type": "function_call_output", "call_id": "c", "output": "ok"},
    ]
    replay = replay_lines(
        [rollout("compacted", {"message": "", "replacement_history": replacement})]
    )
    assert replay.answered_calls() == {"c"}


@pytest.mark.parametrize("lines", [CLAUDE, CODEX], ids=["claude", "codex"])
def test_loaded_history_is_stable(tmp_path: Path, lines: list[str]) -> None:
    """Changing the file before first replay cannot change the selected conversation."""
    from cc_session_core import Session

    path = tmp_path / "selection.jsonl"
    path.write_text("\n".join(lines))
    expected = replay_lines(lines)
    session = Session.load(path)
    path.write_text(user("other", None, "different task"))
    assert session.replay == expected
    assert "different task" not in session.handoff()
    assert "different task" in Session.load(path).handoff()


def test_recover_long_malformed_link(tmp_path: Path) -> None:
    """A short diagnostic excerpt must not cut off the parent link used by replay."""
    from cc_session_core import ParseFailure, Session, iter_transcript_records

    path = tmp_path / "partial.jsonl"
    broken = json.dumps(
        {
            "type": "assistant",
            "message": {"content": "x" * 1000},
            "uuid": "link",
            "parentUuid": "u",
        }
    )
    lines = [user("u", None, "first"), broken, assistant("a", "link", [text("last")])]
    path.write_text("\n".join(lines))
    session = Session.load(path)
    assert len(session.errors) == session.replay.unmodeled == 1
    assert shape(session.replay) == [("prompt", "first"), ("|",), ("text", "last")]
    error = list(iter_transcript_records(path))[1]
    assert isinstance(error, ParseFailure) and len(error.raw) == 600
    with pytest.raises(ValueError, match="partial.jsonl:2:"):
        Session.load(path, strict=True)


def test_codex_event_fallback() -> None:
    """Legacy events obey rollbacks and never duplicate modern response items."""
    prompt = rollout("event_msg", {"type": "user_message", "message": "task"})
    reply = rollout("event_msg", {"type": "agent_message", "message": "answer"})
    events = [prompt, reply]
    expected = [("prompt", "task"), ("|",), ("text", "answer")]
    assert shape(replay_lines([*events, *events, rollback(1)])) == expected
    modern = [message("user", "task"), prompt, message("assistant", "answer"), reply]
    assert shape(replay_lines(modern)) == expected
    assert shape(replay_lines([*modern, rollback(1)])) == []


@pytest.mark.parametrize("provider", ["claude", "codex"])
def test_nested_portable_credentials(tmp_path: Path, provider: str) -> None:
    """Nested credentials stay local across previews and all portable SDK encodings."""
    import asyncio

    from cc_session_core import Session

    secret = "TEST-MARKER"
    payload = json.dumps(
        {"data": json.dumps({"password": secret, "accessToken": secret, "rows": 42})}
    )
    lines = (
        [
            user("u", None, payload),
            assistant("a", "u", [text(payload), call("c")]),
            user("r", "a", [result("c", "Output: " + payload)]),
        ]
        if provider == "claude"
        else [
            message("user", payload),
            message("assistant", payload),
            function_call("c"),
            output("c", "Output: " + json.dumps(json.loads(payload), indent=2)),
        ]
    )
    path = tmp_path / "session.jsonl"
    path.write_text("\n".join(lines))
    session = Session.load(path, strict=True)
    assert secret in str(session.replay)
    assert secret not in session.handoff()
    for fmt in ("replay", "pydantic_ai", "openai", "anthropic"):
        content = str(asyncio.run(session.export(fmt)))
        assert secret not in content
        assert "rows" in content and "[REDACTED]" in content


@pytest.mark.parametrize(
    "value", [{"result": "ok", "rows": 42}, [{"id": 1}, {"id": 2}], 0, False, [], None]
)
def test_structured_codex_output(value: JsonValue) -> None:
    """Objects, arrays and scalar results retain their JSON types in replay text."""
    history = replay_lines([message("user", "go"), function_call("c"), output("c", value)])
    assert json.loads(shape(history)[-1][2]) == value


def test_structured_codex_media() -> None:
    """Nested structured data cannot reintroduce opaque image or encrypted blocks."""
    data: Json = {
        "rows": 42,
        "items": [
            {"type": "input_image", "image_url": "omit-me"},
            {"type": "encrypted_content", "encrypted_content": "omit-me"},
        ],
    }
    history = replay_lines([message("user", "go"), function_call("c"), output("c", data)])
    rendered = shape(history)[-1][2]
    assert "omit-me" not in rendered and json.loads(rendered)["rows"] == 42


def test_mixed_codex_messages(tmp_path: Path) -> None:
    """Keep unmatched event messages while pairing mirrored events in either order."""
    from cc_session_core import Session

    prompt = rollout("event_msg", {"type": "user_message", "message": "task"})
    reply = rollout("event_msg", {"type": "agent_message", "message": "answer"})
    lines = [
        prompt,
        message("assistant", "first"),
        message("user", "task"),
        prompt,
        reply,
        message("assistant", "answer"),
        message("user", "last"),
        reply,
    ]
    path = tmp_path / "mixed.jsonl"
    path.write_text("\n".join(lines))
    session = Session.load(path)
    expected = ["task", "first", "task", "answer", "last", "answer"]
    assert [m.text for m in session.messages] == expected
    assert [part[1] for part in shape(session.replay) if part[0] != "|"] == expected
    assert shape(replay_lines([*lines, rollback(2)])) == [
        ("prompt", "task"),
        ("|",),
        ("text", "first"),
    ]
    assert shape(replay_lines([message("user", "task"), rollback(1), prompt])) == [
        ("prompt", "task")
    ]


@pytest.mark.parametrize("event_first", [True, False])
@pytest.mark.parametrize("tagged", [True, False])
@pytest.mark.parametrize("include_context", [True, False])
def test_rollback_mixed_context(
    tmp_path: Path, event_first: bool, tagged: bool, include_context: bool
) -> None:
    """One typed message plus its UI echo is one turn, even with context between blocks."""
    from cc_session_core import Session

    context = "injected context" if tagged else "<environment_context>cwd</environment_context>"
    event_text = (context + "\n" if include_context else "") + "discarded task"
    event = rollout("event_msg", {"type": "user_message", "message": event_text})
    if tagged:
        response = message(
            "user",
            "injected context",
            "discarded task",
            internal_chat_message_metadata_passthrough={
                "content_item_kinds": ["context", "user.text"]
            },
        )
    else:
        response = message(
            "user", "<environment_context>cwd</environment_context>", "discarded task"
        )
    pair = [event, response] if event_first else [response, event]
    path = tmp_path / "mixed.jsonl"
    lines = [message("user", "keep"), message("assistant", "done"), *pair, function_call("gone")]
    path.write_text("\n".join(lines))
    session = Session.load(path, strict=True)
    assert texts(session.replay, "prompt") == ["keep", "discarded task"]
    assert sum("discarded task" in m.text for m in session.messages) == 1
    path.write_text("\n".join([*lines, rollback(1), output("gone", "discarded result")]))
    session = Session.load(path, strict=True)
    assert shape(session.replay) == [("prompt", "keep"), ("|",), ("text", "done")]
    assert "discarded" not in session.handoff()
    assert not session.capabilities().used_tools


def test_rollback_split_prompt_and_compaction() -> None:
    """A single request split around a context block still has only one rollback boundary."""
    split = message("user", "first", "<skill>local instructions", "last")
    lines = [message("user", "keep"), message("assistant", "done"), split, rollback(1)]
    assert texts(replay_lines(lines), "prompt") == ["keep"]
    lines.extend([rollout("compacted", {"message": "summary"}), split, rollback(2)])
    assert shape(replay_lines(lines)) == [("summary", "summary")]


def test_interactive_claude_return(tmp_path: Path) -> None:
    """Preserve the incoming history on the return trip, never arbitrary attachments."""
    from cc_session_core.replay.handoff import claude_request
    from cc_session_core.replay.portable import portable

    folder = tmp_path / "cc-handoff-test"

    def saved(name: str, value: str, key: str, parent: str) -> str:
        path = str(folder / name)
        file: Json = {"filePath": path, "content": value}
        payload: Json = {
            "type": "file",
            "filename": path,
            "displayPath": name,
            "content": {"type": "text", "file": file},
        }
        return attachment(key, parent, payload, "private context")

    lines = [
        user("u", None, claude_request(folder)),
        saved("handoff.txt", "Original task password=example", "h", "u"),
        saved("instruction.txt", "Review it", "i", "h"),
        saved("other.txt", "unrelated", "o", "i"),
        assistant("a", "o", [text("finished")]),
        user("q", "a", "follow up"),
    ]
    result = portable(replay_lines(lines))
    assert texts(result, "summary") == ["Original task password=[REDACTED]"]
    assert texts(result, "prompt") == ["Review it", "follow up"]
    assert "private context" not in result.model_dump_json()
    lines[0] = user("u", None, "Read this attachment")
    assert not texts(portable(replay_lines(lines)), "summary")

"""A chat in the browser: one person asks, the chosen agents answer."""

import threading
from pathlib import Path

import pytest
from conftest import fake_preflight
from test_runner import ByRole, Responses

from comitia import contract, control, plan, records, roles, runner, service, store, web
from comitia.web import chat

AGENTS = [{"id": "claude", "tool": "claude"}, {"id": "codex", "tool": "codex"}]


@pytest.fixture
def talk(project):
    ask = ByRole(claude=Responses(), codex=Responses())
    page = web.Service(
        project.root,
        can_approve=True,
        preflight=fake_preflight,
        spawn=lambda folder: runner.execute(folder, ask=ask),
    )
    page.ask = ask
    return page


def begin(talk, words="Which cache?", to=("claude", "codex"), **more):
    message = {"question": words, "to": list(to)}
    return talk.start({"agents": AGENTS, "goal": words, "message": message, **more})["run"]


def say(talk, run, words, to=("claude",)):
    request = talk.chat(str(run))["request"]
    return talk.say(
        str(run),
        {"request_id": request and request["id"], "message": {"question": words, "to": list(to)}},
    )


def answers(entry):
    return {reply["who"]: reply["value"] for reply in entry["replies"]}


def test_the_first_message_starts_the_chat(talk):
    talk.ask.scripts["claude"].answers[:] = ["Redis", "Because of TTLs"]
    talk.ask.scripts["codex"].answers[:] = ["Memcached"]
    started = talk.start(
        {
            "agents": AGENTS,
            "goal": "Which cache?",
            "message": {"question": "Which cache?", "to": ["claude", "codex"]},
        }
    )
    assert started == {"run": 1, "chat": True}
    data = talk.chat("1")
    assert data["turn"] == "you" and data["left"] == chat.MESSAGES - 1
    assert [m["id"] for m in data["members"]] == ["claude", "codex"]
    assert answers(data["rounds"][0]) == {"claude": "Redis", "codex": "Memcached"}
    say(talk, 1, "Why?")
    data = talk.chat("1")
    assert [entry["question"] for entry in data["rounds"]] == ["Which cache?", "Why?"]
    assert answers(data["rounds"][1]) == {"claude": "Because of TTLs"}
    # An agent reads what everyone said before, and nobody answers unasked.
    assert "Memcached" in talk.ask.scripts["claude"].prompts[-1]
    assert len(talk.ask.scripts["codex"].prompts) == 1


def test_a_chat_keeps_its_name_while_it_waits(talk):
    talk.ask.scripts["claude"].answers[:] = ["a"]
    begin(talk, to=["claude"])
    row = talk.runs()["runs"][0]
    assert (row["status"], row["label"], row["chat"]) == ("waiting", "Which cache?", True)
    assert control.history_audiences([row]) == {}
    # The run page still treats the same turn as a private request.
    assert talk.run("1")["goal"] is None


def test_finishing_needs_words_and_keeps_the_record(talk):
    talk.ask.scripts["claude"].answers[:] = ["Redis"]
    talk.ask.scripts["codex"].answers[:] = ["Redis too"]
    run = begin(talk)
    request = talk.chat("1")["request"]["id"]
    with pytest.raises(web.ApiError, match="closing note"):
        talk.say("1", {"request_id": request, "final": "  "})
    talk.say("1", {"request_id": request, "final": "Redis it is"})
    data = talk.chat("1")
    assert (data["turn"], data["closing"], data["request"]) == ("ended", "Redis it is", None)
    outputs = runner.report(store.find_run(talk.root, run))["outputs"]
    assert outputs["conclusion"]["value"] == "Redis it is"
    with pytest.raises(web.ApiError, match="moved on"):
        talk.say("1", {"request_id": request, "message": {"question": "x", "to": ["claude"]}})


def test_one_agent_is_enough(talk):
    talk.ask.scripts["codex"].answers[:] = ["Hello"]
    message = {"question": "Hi", "to": ["codex"]}
    talk.start({"agents": AGENTS[1:], "goal": "Hi", "message": message})
    data = talk.chat("1")
    assert answers(data["rounds"][0]) == {"codex": "Hello"}
    assert data["turn"] == "you"


@pytest.mark.parametrize(
    "agents,words",
    [
        ([], "between 1 and 8"),
        ("claude", "Choose the agents"),
        ([AGENTS[0], AGENTS[0]], "different name"),
        ([{"id": "Claude!", "tool": "claude"}], "lowercase names"),
        ([{"id": "lead", "tool": "claude"}], "reserved"),
        ([{"id": "x", "tool": "nope"}], "cannot chat"),
    ],
)
def test_agents_are_checked(talk, agents, words):
    with pytest.raises(web.ApiError, match=words):
        talk.start({"agents": agents, "goal": "x", "message": {"question": "x", "to": ["x"]}})
    assert not talk.runs()["runs"]


@pytest.mark.parametrize(
    "message",
    [
        {"question": " ", "to": ["claude"]},
        {"question": "x", "to": []},
        {"question": "x", "to": ["me"]},
    ],
)
def test_a_bad_message_starts_nothing(talk, message):
    with pytest.raises(web.ApiError):
        talk.start({"agents": AGENTS, "goal": "x", "message": message})
    assert not talk.runs()["runs"]


def test_a_failed_agent_says_why_and_can_be_asked_again(talk):
    talk.ask.scripts["claude"].answers[:] = ["fine"]
    talk.ask.scripts["codex"].answers[:] = ["", ""]  # Two empty answers use up both attempts.
    begin(talk)
    replies = talk.chat("1")["rounds"][0]["replies"]
    assert [reply["state"] for reply in replies] == ["answered", "failed"]
    assert replies[1]["reason"]
    talk.ask.scripts["codex"].answers[:] = ["recovered"]
    say(talk, 1, "Which cache?", to=["codex"])
    data = talk.chat("1")
    assert answers(data["rounds"][1]) == {"codex": "recovered"}
    # The earlier failure stays as it was. Nothing is asked twice behind the person's back.
    assert data["rounds"][0]["replies"][1]["state"] == "failed"


def test_the_next_message_moves_on_after_a_stop(talk):
    def halt(request, cancel):
        cancel.set()
        return Responses("late")(request, cancel)

    talk._spawn = lambda folder: runner.execute(folder, ask=halt, cancel=threading.Event())
    begin(talk)
    data = talk.chat("1")
    assert data["turn"] == "stopped" and data["status"] == "stopped"
    assert {reply["state"] for reply in data["rounds"][0]["replies"]} <= {"stopped", "answered"}
    missing = [r["who"] for r in data["rounds"][0]["replies"] if r["state"] == "stopped"]
    assert missing
    talk.ask.scripts["claude"].answers[:] = ["Short answer"]
    talk._spawn = lambda folder: runner.execute(folder, ask=talk.ask)
    say(talk, 1, "Keep it short")
    data = talk.chat("1")
    assert data["turn"] == "you"
    assert answers(data["rounds"][1]) == {"claude": "Short answer"}
    assert [r["who"] for r in data["rounds"][0]["replies"] if r["state"] == "stopped"] == missing
    assert not talk.ask.scripts["codex"].prompts
    assert control.messages_left(
        records.verify_plan(store.find_run(talk.root, 1)),
        records.Ledger(store.find_run(talk.root, 1)).data["calls"],
    ) == chat.MESSAGES - 2


@pytest.mark.parametrize("after", ["answer", "stop"])
def test_a_message_waits_for_the_last_report(talk, monkeypatch, after):
    talk.ask.scripts["claude"].answers[:] = ["a", "b"]
    write, threads, refused = runner.write, [], []

    def send():
        try:
            say(talk, 1, "Next")
        except web.ApiError as exc:
            refused.append(str(exc))

    def slow(run):
        # The record already says whose turn it is, and the worker still holds the run.
        if not threads:
            if after == "stop":
                run.update_state(status="stopped")
                ledger = records.Ledger(run)
                ledger.data["pending"] = None
                ledger.save()
            threads.append(threading.Thread(target=send))
            threads[0].start()
            threads[0].join(0.3)
        return write(run)

    monkeypatch.setattr(runner, "write", slow)
    begin(talk, to=["claude"])
    threads[0].join()
    assert refused == []
    assert answers(talk.chat("1")["rounds"][-1]) == {"claude": "b"}


def test_a_run_that_stays_busy_says_so(talk, monkeypatch):
    talk.ask.scripts["claude"].answers[:] = ["a"]
    begin(talk, to=["claude"])
    monkeypatch.setattr("comitia.web.service.BUSY_SECONDS", 0)
    with (
        records.execution_lock(store.find_run(talk.root, "1")),
        pytest.raises(web.ApiError, match="busy") as error,
    ):
        say(talk, 1, "Next")
    assert error.value.status == 409


def test_a_stopped_chat_can_be_finished(talk):
    def halt(request, cancel):
        cancel.set()
        return Responses("late")(request, cancel)

    talk._spawn = lambda folder: runner.execute(folder, ask=halt, cancel=threading.Event())
    begin(talk)
    assert talk.chat("1")["turn"] == "stopped"
    with pytest.raises(web.ApiError, match="closing note"):
        talk.say("1", {"final": " "})
    talk._spawn = lambda folder: runner.execute(folder, ask=talk.ask)
    talk.say("1", {"final": "Redis it is"})
    data = talk.chat("1")
    assert (data["turn"], data["closing"]) == ("ended", "Redis it is")
    # Nobody was asked again, and the missing answers stay missing.
    assert not talk.ask.scripts["claude"].prompts and not talk.ask.scripts["codex"].prompts
    assert {r["state"] for r in data["rounds"][0]["replies"]} <= {"stopped", "answered"}


def test_a_dead_worker_does_not_end_the_chat(talk):
    talk.ask.scripts["claude"].answers[:] = ["one"]
    begin(talk, to=["claude"])
    folder = store.find_run(talk.root, 1)
    ledger = records.Ledger(folder)
    ledger.data["pending"] = None
    ledger.begin("lead-1", "lead", "dispatch", 2)
    ledger.finish("lead-1", value={"question": "Next?", "to": ["claude", "codex"]})
    ledger.begin("reply-1-claude", "claude", "reply", 2)
    folder.update_state(status="running", pid=2**30)
    data = talk.chat("1")
    assert (data["status"], data["turn"]) == ("interrupted", "stopped")
    assert [r["state"] for r in data["rounds"][1]["replies"]] == ["stopped", "stopped"]
    talk.ask.scripts["claude"].answers[:] = ["two"]
    say(talk, 1, "Still there?")
    data = talk.chat("1")
    assert answers(data["rounds"][2]) == {"claude": "two"}
    call = records.Ledger(folder).data["calls"]["reply-1-claude"]
    assert (call["state"], call["failure_code"], call["skip"]) == ("failed", "uncertain", True)


def test_words_survive_a_worker_that_never_started(talk):
    def broken(folder):
        raise OSError("no processes left")

    works = talk._spawn
    talk._spawn = broken
    begin(talk, to=["claude"])
    data = talk.chat("1")
    assert data["turn"] == "stuck" and data["rounds"][0]["question"] == "Which cache?"
    with pytest.raises(web.ApiError, match="moved on"):
        say(talk, 1, "Another")
    talk.ask.scripts["claude"].answers[:] = ["Here"]
    talk._spawn = works
    talk.resend("1")
    data = talk.chat("1")
    assert data["turn"] == "you" and answers(data["rounds"][0]) == {"claude": "Here"}
    with pytest.raises(web.ApiError, match="not waiting"):
        talk.resend("1")


def test_a_later_message_survives_a_failed_start_too(talk):
    talk.ask.scripts["claude"].answers[:] = ["one"]
    begin(talk, to=["claude"])

    def broken(folder):
        raise OSError("no processes left")

    works = talk._spawn
    talk._spawn = broken
    say(talk, 1, "Second")
    data = talk.chat("1")
    assert data["turn"] == "stuck"
    assert [entry["question"] for entry in data["rounds"]] == ["Which cache?", "Second"]
    talk._spawn = works
    talk.ask.scripts["claude"].answers[:] = ["two"]
    talk.resend("1")
    assert answers(talk.chat("1")["rounds"][1]) == {"claude": "two"}


def test_a_chat_can_start_from_an_earlier_run(talk, project):
    from test_runner import prepare

    review = prepare(project, goal="Check the cache")
    assert runner.execute(review, ask=Responses("Use TTLs"))["status"] == "done"
    talk.ask.scripts["claude"].answers[:] = ["Because", "More"]
    begin(talk, "Why TTLs?", to=["claude"], about=1)
    assert talk.chat("2")["about"] == 1
    assert "Use TTLs" in talk.ask.scripts["claude"].prompts[0]
    row = talk.runs()["runs"][0]
    assert row["material"] and row["label"] == "Why TTLs?"
    # Going on from a chat hands over the conversation, not its raw record.
    begin(talk, "Go on", to=["claude"], about=2)
    prompt = talk.ask.scripts["claude"].prompts[-1]
    assert "Person, to claude" in prompt and "Because" in prompt
    with pytest.raises(web.ApiError) as missing:
        begin(talk, about=99)
    assert missing.value.status == 404


def test_a_private_run_cannot_be_handed_to_a_chat(talk, project):
    from test_delphi import DELPHI, build, enforced

    talk._preflight = enforced
    run = build(project, DELPHI.replace("max_rounds: 2", "max_rounds: 1"))
    assert runner.execute(run, ask=Responses("1", "2", "3"))["status"] == "done"
    with pytest.raises(web.ApiError, match="Private estimates"):
        begin(talk, about=run.id)


def test_a_second_person_keeps_the_turn_private(talk, project):
    from test_runner import prepare

    two = """participants:
  guest: {human: true}
  delivery: {tool: codex}
lead: {human: true, authority: moderate}
exchange: {type: panel, visibility: shared}
outputs:
  record: {type: transcript, source: exchange}
"""
    run = prepare(project, two, goal="SECRET")
    assert runner.execute(run, ask=Responses())["status"] == "waiting"
    assert not control.is_chat(run)
    assert "SECRET" not in str(talk.runs())
    with pytest.raises(web.ApiError) as refused:
        talk.chat(str(run.id))
    assert refused.value.status == 404
    with pytest.raises(plan.PlanError, match="leads alone"):
        service.check_message(records.verify_plan(run), {"question": "x", "to": ["delivery"]})


def test_a_consultation_that_asks_for_claims_keeps_its_form(talk, project):
    from test_runner import prepare

    recipe = """participants:
  critic: {tool: codex}
lead: {human: true, authority: decide}
exchange: {type: consultation, visibility: shared}
outputs:
  decision: {type: decision, source: lead, primary: true}
  risks: {type: findings, source: participants}
"""
    run = prepare(project, recipe, goal="Look for risks")
    assert runner.execute(run, ask=talk.ask)["status"] == "waiting"
    assert talk.runs()["runs"][0]["chat"] is False
    with pytest.raises(web.ApiError) as missing:
        talk.chat("1")
    assert missing.value.status == 404
    answer = {"request_id": talk.run("1")["pending"]["id"], "role": "lead"}
    talk.resume("1", answer | {"reply": '{"final": "No cache"}'})
    # The closing words are not the end: the lead still writes down the claims.
    pending = talk.run("1")["pending"]
    assert pending["id"] != answer["request_id"]
    answer["request_id"] = pending["id"]
    talk.resume("1", answer | {"reply": "[]"})
    assert talk.runs()["runs"][0]["status"] in {"done", "partial"}


def test_the_last_agents_are_remembered(talk):
    assert talk.chats()["agents"] is None
    talk.ask.scripts["claude"].answers[:] = ["a"]
    agents = [dict(AGENTS[0], model="sonnet", effort="low"), AGENTS[1]]
    message = {"question": "x", "to": ["claude"]}
    talk.start({"agents": agents, "goal": "x", "message": message})
    assert talk.chats()["agents"] == [
        {"id": "claude", "tool": "claude", "model": "sonnet", "effort": "low"},
        {"id": "codex", "tool": "codex", "model": None, "effort": None},
    ]


def test_strict_projects_show_the_plan_first(talk, project):
    project.write(".comitia.yml", "approval: strict")
    message = {"question": "x", "to": ["claude"]}
    payload = {"agents": AGENTS, "goal": "x", "message": message}
    shown = talk.start(payload)["confirmation"]
    assert not talk.runs()["runs"]
    talk.ask.scripts["claude"].answers[:] = ["a"]
    talk.start({**payload, "plan_id": shown["plan"]["plan_id"]})
    assert talk.chat("1")["confirm"] is True


def test_a_read_only_page_sends_nothing(talk):
    talk.ask.scripts["claude"].answers[:] = ["a"]
    begin(talk, to=["claude"])
    talk.can_approve = False
    with pytest.raises(web.ApiError) as refused:
        say(talk, 1, "More")
    assert refused.value.status == 403
    assert talk.chat("1")["turn"] == "you"


def test_a_role_brings_its_brief_and_is_remembered(talk):
    agents = [{"id": "architect", "tool": "claude"}, {"id": "claude", "tool": "claude"}]
    talk.ask.scripts["architect"] = Responses("Keep it behind one interface")
    talk.start(
        {
            "agents": agents,
            "goal": "Which cache?",
            "message": {"question": "Which cache?", "to": ["architect", "claude"]},
        }
    )
    written = records.verify_plan(store.find_run(talk.root, 1)).spec.participants
    brief = roles.of("architect").instructions
    assert brief in written["architect"].instructions
    assert written["claude"].instructions == chat.INSTRUCTIONS
    assert [(a["id"], a["tool"]) for a in talk.chats()["agents"]] == [
        ("architect", "claude"),
        ("claude", "claude"),
    ]


def test_a_second_agent_can_hold_the_same_role():
    assert roles.of("security-2") is roles.of("security")
    assert roles.of("securityx") is None and roles.of("claude") is None


def test_every_role_has_a_picture():
    faces = (Path(web.__file__).parent / "static" / "faces.js").read_text(encoding="utf-8")
    pictures = faces.split("const ROLES = {", 1)[1].split("\n};", 1)[0]
    for role in roles.ROLES:
        assert f"\n  {role.id}: [" in pictures
        assert contract._ID.fullmatch(role.id)

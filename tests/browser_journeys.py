"""Explicit browser suite. See CONTRIBUTING.md for the wheel command."""

import json
import re
import threading
from pathlib import Path

import pytest
from conftest import fake_preflight
from crossby import api
from playwright.sync_api import expect, sync_playwright
from test_runner import ByRole, Responses
from typer.testing import CliRunner

from comitia import catalog, commands, contract, recipe, runner, web


@pytest.fixture
def browser_page(project):
    ask = ByRole(delivery=Responses("stage", "only delivery"), reliability=Responses("retry"))
    service = web.Service(
        project.root,
        can_approve=True,
        preflight=fake_preflight,
        spawn=lambda folder: runner.execute(folder, ask=ask),
    )
    server = web.serve(service)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        with sync_playwright() as pw:
            browser = pw.chromium.launch(channel="chrome")
            page = browser.new_context().new_page()
            errors = []
            page.on("pageerror", lambda exc: errors.append(str(exc)))
            page.set_default_timeout(7000)
            page.goto(server.url() + "#/new")
            # Wait for the first route before exercising navigation.
            page.get_by_role("combobox", name="Recipe").wait_for(timeout=30_000)
            yield page, service, ask
            browser.close()
            assert not errors
    finally:
        server.shutdown()
        server.server_close()
        thread.join()


def confirm(page, yes=True):
    """Answer the page's own dialog and return what it asked."""
    dialog = page.locator("dialog.ask")
    expect(dialog).to_be_visible()
    words = dialog.inner_text()
    dialog.locator("button[value=yes]" if yes else "button[value=no]").click()
    expect(dialog).to_have_count(0)
    return words


def open_run(page, run):
    page.goto(page.url.split("#")[0] + f"#/run/{run.id}")


def start_chair(page, service):
    page.get_by_text("I’ll lead").click()
    page.get_by_placeholder("What should we decide or produce?").fill("Offline beta")
    page.get_by_text("Show the plan", exact=True).click()
    page.get_by_text("Approve and run", exact=True).evaluate(
        "button => {button.click(); button.click()}"
    )
    expect(page.get_by_label("Message", exact=True)).to_be_visible()
    ref = str(service.runs()["runs"][0]["run"])
    # These journeys follow the run page, where several people can take turns.
    page.goto(page.url.split("#")[0] + f"#/run/{ref}")
    expect(page.get_by_label("Question", exact=True)).to_be_visible()
    return ref


@pytest.mark.parametrize("strict", [False, True])
def test_direct_start_once(browser_page, project, strict):
    page, service, _ask = browser_page
    if strict:
        project.write(".comitia.yml", "approval: strict")
    page.get_by_text("I’ll lead").click()
    page.get_by_placeholder("What should we decide or produce?").fill("Offline beta")
    page.get_by_text("Run now", exact=True).evaluate("button => {button.click(); button.click()}")
    if strict:
        approve = page.get_by_text("Approve and run", exact=True)
        expect(approve).to_be_visible()
        assert not service.runs()["runs"]
        approve.click()
    expect(page.get_by_label("Message", exact=True)).to_be_visible()
    assert page.url.endswith("#/chat/1")
    assert len(service.runs()["runs"]) == 1


def test_read_only_page_plans_without_starting(browser_page):
    page, service, _ = browser_page
    service.can_approve = False
    page.route("**/api/workspace", lambda route: route.abort(), times=1)
    page.reload()
    run = page.get_by_role("button", name="Run now", exact=True)
    expect(run).to_be_enabled()
    page.get_by_role("button", name="Retry project").click()
    expect(run).to_be_disabled()
    page.reload()
    page.get_by_text("I’ll lead").click()
    page.get_by_placeholder("What should we decide or produce?").fill("Offline beta")
    expect(run).to_be_disabled()
    expect(page.locator("#stage")).to_contain_text("This page is read-only.")
    page.get_by_role("button", name="Show the plan", exact=True).click()
    expect(page.get_by_role("button", name="Approve and run", exact=True)).to_be_disabled()
    assert not service.runs()["runs"]


@pytest.mark.parametrize("immediate", [False, True])
def test_chair(browser_page, immediate):
    page, service, ask = browser_page
    if immediate:
        page.set_viewport_size({"width": 375, "height": 768})
        page.emulate_media(color_scheme="dark")
    ref = start_chair(page, service)
    assert len(service.runs()["runs"]) == 1
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
    ids = set()
    turns = (
        []
        if immediate
        else [
            {"to": ["delivery", "reliability"], "question": "Ship?"},
            {"to": ["delivery"], "question": "Agree with @reliability?"},
        ]
    )
    turns.append({"final": "Beta stays internal."})
    for reply in turns:
        field = page.get_by_label("Question", exact=True)
        expect(field).to_have_value("")
        request = service.run(ref)["pending"]
        assert request["id"] not in ids
        ids.add(request["id"])
        if "final" in reply:
            page.get_by_text("End discussion", exact=True).click()
            page.get_by_label("Decision", exact=True).fill(reply["final"])
            page.get_by_text("Approve decision", exact=True).click()
        else:
            field.fill("@del")
            field.press("Enter")
            if "reliability" in reply["to"]:
                page.get_by_text("@reliability +", exact=True).press("Enter")
            field.fill(reply["question"])
            page.reload()
            expect(field).to_have_value(reply["question"])
            page.get_by_text("Ask", exact=True).click()
            expect(field).to_have_value("")
    expect(page.locator(".outcome .prose")).to_have_text("Beta stays internal.")
    page.reload()
    expect(page.locator(".outcome .prose")).to_have_text("Beta stays internal.")
    assert page.evaluate("sessionStorage.length") == 0
    assert [len(ask.scripts[k].prompts) for k in ("delivery", "reliability")] == (
        [0, 0] if immediate else [2, 1]
    )
    result = CliRunner().invoke(commands.app, ["report", ref, "--json"])
    assert result.exit_code == 0
    outputs = json.loads(result.stdout)["outputs"]
    assert outputs["decision"]["value"] == "Beta stays internal."
    transcript = outputs["record"]["value"]
    assert len(transcript) == (1 if immediate else 6)
    if not immediate:
        assert [t["role"] for t in transcript] == [
            "lead",
            "delivery",
            "reliability",
            "lead",
            "delivery",
            "lead",
        ]
        assert transcript[3]["value"] == "Agree with @reliability?"
        published = service.run(ref)["outputs"]["record"]["value"]
        assert published[0]["to"] == ["delivery", "reliability"]
        assert published[3]["to"] == ["delivery"]
        assert "to" not in published[-1]


def test_denied(browser_page):
    page, service, _ = browser_page
    service.can_approve = False
    page.get_by_role("combobox", name="Recipe").select_option("human-council")
    page.get_by_placeholder("What should we decide or produce?").fill("Denied")
    page.get_by_text("Show the plan", exact=True).click()
    expect(page.get_by_text("Approve and run", exact=True)).to_be_disabled()
    assert not service.runs()["runs"]


def test_check_prerequisites_before_installing_skills(browser_page, project, setup_checks):
    page, _, _ = browser_page
    page.get_by_role("link", name="Setup").click()
    page.get_by_role("button", name="Check prerequisites").click()
    expect(page.locator("#stage")).to_contain_text("Install a supported CLI.")
    expect(page.locator("#stage")).to_contain_text("Windows · Python 3.14.0")
    expect(page.locator("#stage")).to_contain_text("GitHub CLI unchecked")
    page.get_by_text("AI command versions and downloads", exact=True).click()
    expect(page.locator("#stage")).to_contain_text("not installed")
    vendor = page.get_by_role("link", name="codex installation guide")
    expect(vendor).to_have_attribute("href", "https://github.com/openai/codex")
    expect(vendor).to_have_attribute("rel", "noopener noreferrer")
    assert not (project.root / ".claude").exists()
    page.get_by_role("button", name="Install discuss for Claude Code").click()
    confirm(page)
    expect(page.locator("#stage")).to_contain_text("The current discuss skill is installed.")
    setup_checks.inspect_setup.assert_called_once_with(
        project.root, product="comitia", accounts=False, versions=True
    )


def test_stale_reads(browser_page):
    page, service, _ = browser_page
    start_chair(page, service)
    expect(page.locator("#recent-runs")).to_contain_text("Offline beta")
    page.evaluate("""() => {
        const read = window.fetch
        window.fetch = (...args) => {
            if (args[0] !== "/api/runs") return read(...args)
            window.fetch = read
            return new Promise(resolve => {
                document.body.dataset.held = "yes"
                window.releaseList = () => resolve(Response.json({
                    runs:[{label:"STALE_GOAL",run:1,status:"done"}]
                }))
            })
        }
    }""")
    page.get_by_text("Refresh", exact=True).click()
    expect(page.locator("body")).to_have_attribute("data-held", "yes")
    page.get_by_text("Refresh", exact=True).click()
    expect(page.locator("#recent-runs")).to_contain_text("Offline beta")
    page.evaluate("async () => {window.releaseList(); await new Promise(requestAnimationFrame)}")
    expect(page.locator("#recent-runs")).to_contain_text("Offline beta")
    page.get_by_role("link", name="Setup").click()
    expect(page.locator("#stage")).to_contain_text("Version")
    expect(page.locator("body")).not_to_contain_text("STALE_GOAL")
    expect(page.get_by_label("Reply", exact=True)).to_have_count(0)


def test_inspection_is_discarded_after_handoff(browser_page, project):
    from test_runner import prepare

    page, _, _ = browser_page
    run = prepare(project, material=[project.root / "PRD.md"])
    assert runner.execute(run, ask=Responses("answer"))["status"] == "done"
    page.goto(page.url.split("#")[0] + f"#/run/{run.id}")
    expect(page.get_by_text("Captured material", exact=True)).to_be_visible()
    page.evaluate("""() => {
        const read = window.fetch
        window.fetch = (path,...args) => path.endsWith("/material")
          ? new Promise(resolve => {
              window.late = () => resolve(Response.json({files:[{name:"STALE",text:"SECRET"}]}))
              document.body.dataset.pending = "yes"
            }) : read(path,...args)
    }""")
    old = page.get_by_text("Captured material", exact=True).locator("..").element_handle()
    page.get_by_text("Captured material", exact=True).click()
    expect(page.locator("body")).to_have_attribute("data-pending", "yes")
    page.get_by_text("New run", exact=True).click()
    start_chair(page, web.Service(project.root, can_approve=True))
    page.evaluate("async () => {window.late(); await new Promise(requestAnimationFrame)}")
    expect(page.locator("#stage")).not_to_contain_text("SECRET")
    assert "SECRET" not in old.text_content()
    expect(page.get_by_label("Question", exact=True)).to_be_visible()


def test_handoff_conflict_retries_read_only(browser_page):
    page, service, ask = browser_page
    ref = start_chair(page, service)
    path = "**/api/runs/" + ref
    page.route(path, lambda route: route.fulfill(status=409, json={"error": "Changed"}), times=1)
    page.reload()
    expect(page.get_by_text("Waiting for lead", exact=True)).to_be_visible()
    assert len(service.runs()["runs"]) == 1
    assert not ask.scripts["delivery"].prompts


def test_approval_during_slow_refresh(browser_page):
    page, service, _ = browser_page
    ref = start_chair(page, service)
    page.evaluate(
        """ref => {
      const read = window.fetch
      window.fetch = (path, ...args) => {
        if (path !== "/api/runs/" + ref) return read(path,...args)
        window.fetch = read
        document.body.dataset.held = "yes"
        return new Promise(resolve => {
          window.releaseDetail = () => resolve(Response.json({status:"stale"}))
        })
      }
    }""",
        ref,
    )
    page.get_by_text("Refresh", exact=True).click()
    expect(page.locator("body")).to_have_attribute("data-held", "yes")
    page.get_by_text("End discussion", exact=True).click()
    page.get_by_label("Decision", exact=True).fill("Ready after tests")
    page.get_by_text("Approve decision", exact=True).click()
    expect(page.locator("#stage")).to_contain_text("Ready after tests")
    page.evaluate("async () => {window.releaseDetail(); await new Promise(requestAnimationFrame)}")
    expect(page.locator("#stage")).to_contain_text("Ready after tests")


def test_same_request_and_queued_ack(browser_page):
    page, service, ask = browser_page
    ref = start_chair(page, service)
    field = page.get_by_label("Question", exact=True)
    send = page.get_by_text("Ask", exact=True)
    field.fill("@unknown")
    expect(send).to_be_disabled()
    page.get_by_text("@delivery +", exact=True).click()
    field.fill("<img onerror='broken'>")
    field.evaluate("el => el.setSelectionRange(2,5)")
    for _ in range(2):
        with page.expect_response(
            lambda response: response.url.endswith(f"/api/runs/{ref}?poll=1")
        ):
            pass
        expect(field).to_be_focused()
        assert field.evaluate("el => [el.selectionStart,el.selectionEnd]") == [2, 5]
    other = page.context.new_page()
    other.goto(page.url)
    other_field = other.get_by_label("Question", exact=True)
    expect(other_field).to_have_value("")
    other_field.fill("Stale")
    queued = []
    service._spawn = queued.append
    page.evaluate("""() => {
        const read = window.fetch
        window.fetch = async (...args) => {
            const response = await read(...args)
            if (args[1]?.method === "POST" && args[0].endsWith("/resume"))
                throw Error("Lost acknowledgement")
            return response
        }
    }""")
    send.evaluate("button => {button.click(); button.click()}")
    expect(page.locator("#stage")).to_contain_text("Reply queued")
    expect(field).to_have_count(0)
    expect(other_field).to_have_count(0)
    assert not other.evaluate("sessionStorage.length")
    assert not page.evaluate("sessionStorage.length")
    assert len(queued) == 1
    assert runner.execute(queued[0], ask=ask)["status"] == "waiting"
    expect(field).to_have_value("")
    expect(page.locator(".conversation")).to_contain_text("<img onerror='broken'>")
    expect(page.locator(".conversation img")).to_have_count(0)
    assert len(ask.scripts["delivery"].prompts) == 1
    other.close()


def test_generic_reply_survives_transient_errors(browser_page):
    from comitia import records, store

    page, service, _ = browser_page
    ref = start_chair(page, service)
    ledger = records.Ledger(store.find_run(service.root, ref))
    ledger.data["pending"].pop("turn_action")
    ledger.save()
    page.reload()
    field = page.get_by_label("Reply", exact=True)
    field.fill("Draft for the same live request")
    lost = page.get_by_role("alert").filter(has_text="Comitia is not responding")
    page.route("**/api/runs/" + ref + "*", lambda route: route.abort())
    page.get_by_text("Refresh", exact=True).click()
    expect(lost).to_be_visible()
    expect(field).to_have_value("Draft for the same live request")
    page.unroute("**/api/runs/" + ref + "*")
    page.get_by_text("Try again", exact=True).click()
    expect(lost).to_have_count(0)
    expect(field).to_have_value("Draft for the same live request")

    def fail_post(route):
        if route.request.method == "POST":
            route.fulfill(status=409, json={"error": "Stale approval"})
        else:
            route.continue_()

    page.route("**/api/runs/" + ref + "/resume", fail_post)
    with page.expect_response(lambda r: r.status == 409):
        page.get_by_text("Approve reply and resume", exact=True).click()
    expect(field).to_have_value("Draft for the same live request")
    assert not page.evaluate("sessionStorage.length")


def test_accepted_reply_clears_draft_after_navigation(browser_page):
    page, service, _ = browser_page
    start_chair(page, service)
    page.get_by_text("End discussion", exact=True).click()
    page.get_by_label("Decision", exact=True).fill("Close after testing")
    page.evaluate("""() => {
        const read = window.fetch
        window.fetch = async (path,...args) => {
            const response = await read(path,...args)
            if (!path.endsWith("/resume") || args[0].method !== "POST") return response
            return new Promise(resolve => {
                window.releaseAck = () => resolve(response)
                document.body.dataset.held = "yes"
            })
        }
    }""")
    page.get_by_text("Approve decision", exact=True).click()
    expect(page.locator("body")).to_have_attribute("data-held", "yes")
    page.get_by_role("link", name="Setup").click()
    expect(page.locator("#stage")).to_contain_text("Version")
    page.evaluate("window.releaseAck()")
    page.wait_for_function("sessionStorage.length === 0")
    expect(page.locator("#stage")).to_contain_text("Version")


def test_composer_locks_during_preflight(browser_page):
    page, service, _ = browser_page
    start_chair(page, service)
    page.get_by_text("@delivery +", exact=True).click()
    page.get_by_label("Question", exact=True).fill("Ready?")
    page.evaluate("""() => {
        const read = window.fetch
        window.fetch = (path,...args) => {
            if (!path.endsWith("/resume") || args[0].method !== "GET") return read(path,...args)
            return new Promise(resolve => {
                window.releasePreview = () => resolve(read(path,...args))
                document.body.dataset.held = "yes"
            })
        }
    }""")
    page.get_by_text("Ask", exact=True).click()
    expect(page.locator("body")).to_have_attribute("data-held", "yes")
    expect(page.locator(".compose")).to_have_js_property("inert", True)
    page.evaluate("window.releasePreview()")
    expect(page.locator(".conversation")).to_contain_text("Ready?")
    expect(page.locator(".compose")).to_have_js_property("inert", False)


def test_fallback_and_late_reply(browser_page):
    from comitia import records, store

    page, service, _ = browser_page
    ref = start_chair(page, service)
    ledger = records.Ledger(store.find_run(service.root, ref))
    req = ledger.data["pending"]
    req["turn_action"]["members"] = "broken"
    ledger.save()
    page.reload()
    expect(page.get_by_label("Reply", exact=True)).to_be_visible()
    req["turn_action"]["members"] = ["delivery", "reliability"]
    req["turn_action"]["version"] = 99
    ledger.save()
    page.reload()
    page.get_by_label("Reply", exact=True).fill("Test")
    assert not page.evaluate("sessionStorage.length")
    req["expires"] = 1
    ledger.save()
    page.reload()
    expect(page.get_by_label("Reply", exact=True)).to_be_enabled()
    assert service.run(ref)["pending"]["id"] == req["id"]


def test_one_private_question(browser_page, project):
    from comitia import recipe

    text = (
        recipe.builtins()["human-council"]
        .replace("shared", "private")
        .replace("max_rounds: 3", "max_rounds: 1")
    )
    project.write("recipes/human-council.yml", text)
    page, service, _ = browser_page
    page.add_init_script(
        """Object.defineProperty(window, 'sessionStorage', {get() {throw Error("blocked")}})"""
    )
    page.reload()
    start_chair(page, service)
    expect(page.locator(".compose")).to_contain_text("Directed replies")
    page.get_by_text("@delivery +", exact=True).click()
    page.get_by_label("Question", exact=True).fill("Ready?")
    page.get_by_text("Ask", exact=True).click()
    expect(page.get_by_label("Decision", exact=True)).to_be_visible()
    expect(page.locator(".recipient")).to_have_count(0)
    expect(page.get_by_text("Back to question")).to_be_hidden()
    project.write("recipes/human-council.yml", recipe.builtins()["brief"])
    page.get_by_text("New run", exact=True).click()
    expect(page.get_by_text("Show the plan", exact=True)).to_be_visible()
    expect(page.get_by_text("I’ll lead")).to_have_count(0)


def test_empty_chair_draft_does_not_return(browser_page):
    page, service, _ = browser_page
    start_chair(page, service)
    page.get_by_text("@delivery +", exact=True).click()
    page.get_by_text("@delivery ×", exact=True).click()
    page.get_by_text("End discussion", exact=True).click()
    page.get_by_text("Back to question", exact=True).click()
    assert page.evaluate("sessionStorage.length") == 0
    page.reload()
    expect(page.get_by_label("Question", exact=True)).to_have_value("")
    expect(page.get_by_text("@delivery +", exact=True)).to_be_visible()


def test_separate_closing_draft(browser_page):
    page, service, _ = browser_page
    start_chair(page, service)
    question = page.get_by_label("Question", exact=True)
    decision = page.get_by_label("Decision", exact=True)
    page.get_by_text("@delivery +", exact=True).press("Enter")
    expect(page.get_by_text("@delivery ×", exact=True)).to_be_focused()
    question.fill("Question draft")
    page.get_by_text("End discussion", exact=True).click()
    expect(decision).to_have_value("")
    decision.fill("Decision draft")
    page.reload()
    expect(decision).to_have_value("Decision draft")
    page.get_by_text("Back to question", exact=True).click()
    expect(question).to_have_value("Question draft")
    page.get_by_text("Discard", exact=True).click()
    assert not page.evaluate("sessionStorage.length")


def test_two_rounds(browser_page):
    page, service, ask = browser_page
    ask.scripts.update(operations=Responses("O1", "O2"), support=Responses("S1", "S2"))
    page.get_by_text("Let them discuss", exact=True).click()
    page.get_by_placeholder("What should we decide or produce?").fill("Discuss")
    page.get_by_text("Show the plan", exact=True).click()
    page.get_by_text("Approve and run", exact=True).click()
    expect(page.locator(".outcome article")).to_have_count(4)
    expect(page.locator("[data-group='Round 2']")).to_contain_text("S2")
    expect(page.locator(".recipient")).to_have_count(0)
    assert "O1" not in ask.scripts["support"].prompts[0]
    assert "O1" in ask.scripts["support"].prompts[1]
    page.get_by_text("Run it again", exact=True).click()
    expect(page.get_by_placeholder("What should we decide or produce?")).to_have_value("Discuss")
    assert len(service.runs()["runs"]) == 1


def test_consultation(browser_page, project):
    from test_runner import prepare

    page, _, _ = browser_page
    run = prepare(
        project,
        """participants:
  delivery: {tool: codex}
lead: {human: true, authority: moderate}
exchange: {type: consultation, max_rounds: 1, visibility: shared}
outputs:
  answer: {type: answer, source: lead}
""",
    )
    assert runner.execute(run)["status"] == "waiting"
    page.goto(page.url.split("#")[0] + f"#/run/{run.id}")
    expect(page.get_by_text("Consult delivery", exact=True)).to_be_visible()
    expect(page.locator(".recipient")).to_have_count(0)
    expect(page.locator(".compose")).to_contain_text("Only the selected expert answers")
    field = page.get_by_label("Question", exact=True)
    field.fill("Ready?")
    page.route(f"**/api/runs/{run.id}", lambda route: route.abort(), times=1)
    page.get_by_text("Refresh", exact=True).click()
    expect(page.get_by_text("Comitia is not responding", exact=False)).to_be_visible()
    expect(field).to_have_value("Ready?")
    page.get_by_text("Try again", exact=True).click()
    assert not page.evaluate("sessionStorage.length")
    page.get_by_text("Ask", exact=True).click()
    final = page.get_by_label("Final answer", exact=True)
    final.fill("Tentative")

    def reject(route):
        if route.request.method == "POST":
            route.fulfill(status=409, json={"error": "Retry"})
        else:
            route.continue_()

    page.route("**/resume", reject)
    with page.expect_response(lambda response: response.status == 409):
        page.get_by_text("Approve final answer", exact=True).click()
    expect(final).to_have_value("Tentative")
    page.unroute("**/resume", reject)
    assert not page.evaluate("sessionStorage.length")
    page.get_by_text("Approve final answer", exact=True).click()
    expect(page.locator(".outcome")).to_contain_text("Nonbinding answer")


def test_debate(browser_page, project):
    from test_runner import prepare

    page, _, ask = browser_page
    run = prepare(
        project,
        """participants:
  delivery: {tool: codex, stance: Ship soon}
  reliability: {tool: claude, stance: Wait for tests}
  editor: {human: true}
lead: {participant: editor, authority: decide}
exchange: {type: debate, visibility: shared}
outputs:
  choice: {type: decision, source: lead, primary: true}
  notes: {type: transcript, source: exchange}
""",
    )
    ask.scripts.update(delivery=Responses("1", "2", "3"), reliability=Responses("4", "5", "6"))
    assert runner.execute(run, ask=ask)["status"] == "waiting"
    page.goto(page.url.split("#")[0] + f"#/run/{run.id}")
    page.get_by_label("Decision", exact=True).fill("Wait")
    expect(page.locator(".recipient")).to_have_count(0)
    page.get_by_text("Approve reply and resume", exact=True).click()
    expect(page.locator(".outcome .prose")).to_have_text("Wait")
    expect(page.locator("[data-group] h3")).to_have_text(
        ["Opening", "Rebuttal", "Closing", "Lead’s conclusion"]
    )


def test_scheduled_speaker(browser_page, project):
    from test_runner import prepare

    page, _, _ = browser_page
    run = prepare(
        project,
        """participants:
  delivery: {tool: codex}
  guest: {human: true}
exchange: {type: discussion, visibility: private, max_rounds: 1}
outputs:
  record: {type: transcript, source: exchange}
""",
    )
    assert runner.execute(run, ask=Responses("PRIVATE_SAME_ROUND"))["status"] == "waiting"
    page.goto(page.url.split("#")[0] + f"#/run/{run.id}")
    page.get_by_label("Contribution", exact=True).fill("A suggestion")
    expect(page.locator("#stage")).not_to_contain_text("PRIVATE_SAME_ROUND")
    expect(page.locator(".recipient")).to_have_count(0)
    assert not page.evaluate("sessionStorage.length")
    page.get_by_text("Approve reply and resume", exact=True).click()
    expect(page.locator(".outcome")).to_contain_text("A suggestion")


def test_live_feed_preserves_rows(browser_page, project):
    from test_routing import PANEL
    from test_runner import prepare

    from comitia import records

    page, _, _ = browser_page
    run = prepare(project, PANEL.replace("private", "shared"))
    run.update_state(status="stopped")
    ledger = records.Ledger(run)
    ledger.begin("lead-0", "lead", "dispatch", 1)
    ledger.finish("lead-0", value={"question": "Ready?", "to": ["a", "b"]})
    page.goto(page.url.split("#")[0] + f"#/run/{run.id}")
    feed = page.locator(".live-turns")
    expect(feed).to_contain_text("Ready?")
    expect(feed).not_to_contain_text("No reply")
    first = feed.locator("article").element_handle()
    # Replies are committed in parallel and displayed in the chair's order.
    ledger.begin("reply-0-b", "b", "reply", 1)
    ledger.finish("reply-0-b", value="Later in the list")
    page.get_by_text("Refresh", exact=True).click()
    fast = feed.get_by_text("Later in the list", exact=True)
    expect(fast).to_be_visible()
    fast.evaluate("node => window.getSelection().selectAllChildren(node)")
    ledger.begin("reply-0-a", "a", "reply", 1)
    ledger.finish("reply-0-a", value="Yes")
    page.get_by_text("Refresh", exact=True).evaluate("button => button.click()")
    expect(feed.locator("article .prose")).to_have_text(["Ready?", "Yes", "Later in the list"])
    assert page.evaluate("window.getSelection().toString()") == "Later in the list"
    assert first.evaluate("node => node.isConnected")


@pytest.mark.parametrize("action", ["Dismiss", "Close"])
def test_review_and_annotations(browser_page, project, action):
    from test_claims import CLAIM, REVIEW
    from test_runner import prepare

    page, service, _ = browser_page
    run = prepare(project, REVIEW)
    assert runner.execute(run, ask=Responses(CLAIM))["status"] == "done"
    page.goto(page.url.split("#")[0] + f"#/run/{run.id}")
    expect(page.locator(".outcome")).to_contain_text("F1 · risk")
    words = page.get_by_label("Note or reason for F1")
    words.fill("Checked by owner")
    page.get_by_text("Add note", exact=True).click()
    expect(page.locator(".outcome")).to_contain_text("Checked by owner")
    page.get_by_text("Show as Markdown…").click()
    expect(page.get_by_text("Copy as Markdown")).to_be_visible()
    expect(words).to_have_value("")
    words.fill("No longer applicable")
    page.get_by_text(action, exact=True).click()
    expect(page.locator(".outcome")).to_contain_text("No longer applicable")
    expected = "dismissed" if action == "Dismiss" else "resolved"
    assert service.run(str(run.id))["report"]["findings"][0]["status"] == expected


def test_findings_start_with_blockers_and_advance(browser_page, project):
    from test_claims import REVIEW
    from test_runner import prepare

    page, service, _ = browser_page
    run = prepare(project, REVIEW)
    claims = [
        {"title": "wording", "severity": "advice"},
        {"title": "data loss", "severity": "blocker", "detail": "Retries **drop** the order."},
        {"title": "double charge", "severity": "blocker"},
    ]
    assert runner.execute(run, ask=Responses(json.dumps(claims)))["status"] == "done"
    page.goto(page.url.split("#")[0] + f"#/run/{run.id}")
    rows = page.locator(".finding")
    expect(rows.locator(".title")).to_have_text(
        ["F2 · data loss", "F3 · double charge", "F1 · wording"]
    )
    opened = page.locator(".finding[open]")
    expect(opened).to_have_count(1)
    expect(opened.locator(".prose strong")).to_have_text("drop")
    # Every finding is open, so a status filter would do nothing.
    expect(page.get_by_role("group", name="Finding status")).to_have_count(0)
    page.get_by_label("Note or reason for F2").fill("Fixed")
    opened.get_by_text("Close", exact=True).click()
    expect(opened.locator(".title")).to_have_text("F3 · double charge")
    expect(opened.locator("> summary")).to_be_focused()
    page.get_by_role("group", name="Finding status").get_by_text("Resolved").click()
    expect(page.locator(".finding:visible .title")).to_have_text(["F2 · data loss"])
    assert service.run(str(run.id))["report"]["findings"][1]["status"] == "resolved"


def test_model_markdown_never_becomes_markup(browser_page, project):
    from test_runner import prepare

    page, _, _ = browser_page
    text = (
        "## Plan\n\n1. Ship **10%**\n2. Watch `queue_depth`\n\n"
        '<img src=x onerror="document.body.dataset.ran = 1">\n\n'
        "[bad](javascript:alert(1)) and [docs](https://example.com/a)"
    )
    run = prepare(project)
    assert runner.execute(run, ask=Responses(text))["status"] == "done"
    page.goto(page.url.split("#")[0] + f"#/run/{run.id}")
    body = page.locator(".outcome .prose")
    expect(body.locator("li")).to_have_text(["Ship 10%", "Watch queue_depth"])
    expect(body).to_contain_text("<img src=x onerror=")
    expect(body).to_contain_text("[bad](javascript:alert(1))")
    expect(body.locator("img")).to_have_count(0)
    link = body.locator("a")
    expect(link).to_have_count(1)
    expect(link).to_have_attribute("href", "https://example.com/a")
    expect(link).to_have_attribute("rel", "noreferrer noopener")
    assert page.evaluate("document.body.dataset.ran") is None


TWO_PEOPLE = """participants:
  guest: {human: true}
  delivery: {tool: codex}
lead: {human: true, authority: moderate}
exchange: {type: panel, visibility: shared}
outputs:
  record: {type: transcript, source: exchange}
"""


def test_runs_put_waiting_first_and_filter(browser_page, project):
    from test_claims import CLAIM, REVIEW
    from test_runner import prepare

    page, service, _ = browser_page
    review = prepare(project, REVIEW, goal="Check the retry path")
    assert runner.execute(review, ask=Responses(CLAIM))["status"] == "done"
    start_chair(page, service)
    council = prepare(project, TWO_PEOPLE, goal="Salary bands")
    assert runner.execute(council, ask=Responses())["status"] == "waiting"
    page.locator(".nav").get_by_text("Runs").click()
    waiting = page.locator("section").filter(has=page.get_by_role("heading", name="Needs a reply"))
    row = waiting.locator(".run-row")
    expect(row).to_have_count(1)
    # Somebody else may pick this request up, so the list leaves the goal out.
    expect(row).to_contain_text("sample#3")
    expect(page.locator("#stage")).not_to_contain_text("Salary bands")
    # A chat always waits for its own person. It keeps its name and asks for nothing.
    chat = page.locator(".run-row").filter(has_text="Offline beta")
    expect(chat).to_contain_text("Your turn")
    page.get_by_role("group", name="Show runs").get_by_text("Chats").click()
    expect(page.locator(".run-row")).to_have_count(1)
    page.get_by_role("group", name="Show runs").get_by_text("All").click()
    expect(page.locator("#waiting-count")).to_have_text("1")
    expect(page).to_have_title("(1) Runs · comitia · " + project.root.name)
    search = page.get_by_role("searchbox", name="Filter runs")
    search.fill("RETRY")
    expect(page.locator(".run-row")).to_have_count(1)
    expect(page.locator(".run-row")).to_contain_text("1 open")
    search.fill("nothing like this")
    page.get_by_text("Clear filters", exact=True).click()
    expect(page.locator(".run-row")).to_have_count(3)
    page.get_by_role("group", name="Show runs").get_by_text("Open findings").click()
    expect(page.locator(".run-row")).to_have_count(1)
    page.get_by_role("group", name="Show runs").get_by_text("All").click()
    page.get_by_role("link", name="Reply to run 3").click()
    expect(page.get_by_text("Your turn")).to_be_visible()


def test_compare_follows_a_finding_across_a_recheck(browser_page, project):
    from test_claims import CLAIM, REVIEW
    from test_runner import prepare

    page, _, _ = browser_page
    material = [project.root / "PRD.md"]
    first = prepare(project, REVIEW, material=material)
    assert runner.execute(first, ask=Responses(CLAIM))["status"] == "done"
    second = prepare(project, REVIEW, material=material, prior=first.id)

    def ask(request, cancel):
        verdict = '{"F1":{"verdict":"open","reason":"still here"}}'
        answer = verdict if "· recheck" in request.prompt else "[]"
        return Responses(answer)(request, cancel)

    assert runner.execute(second, ask=ask)["status"] == "done"
    page.goto(page.url.split("#")[0] + "#/runs")
    page.get_by_text("Compare runs", exact=True).click()
    page.get_by_label(f"Compare run {second.id}").check()
    expect(page.get_by_text("Choose one more run.")).to_be_visible()
    page.get_by_label(f"Compare run {first.id}").check()
    page.get_by_text(f"Compare #{first.id} and #{second.id}", exact=True).click()
    cells = page.locator("tbody tr td")
    expect(cells).to_have_text(["F1 risk Blocker", "New", "Open"])


def test_request_reads_as_a_request(browser_page):
    page, service, _ = browser_page
    ref = start_chair(page, service)
    request = page.locator(".request")
    expect(request.locator(".goal")).to_have_text("Offline beta")
    exact = request.get_by_text("Exact request", exact=True)
    raw = request.locator("pre.material").last
    expect(raw).not_to_be_visible()
    exact.click()
    expect(raw).to_contain_text(service.run(ref)["pending"]["prompt"])


@pytest.mark.parametrize("publish", [False, True])
def test_reviser(browser_page, project, publish):
    from test_drafts import DRAFT
    from test_runner import prepare

    page, _, _ = browser_page
    text = DRAFT.replace("editor: {tool: claude}", "editor: {human: true}")
    if publish:
        text = (
            text.replace("type: artifact", "type: artifact, primary: true")
            + "  history: {type: transcript, source: exchange}\n"
        )
    run = prepare(project, text, material=[project.root / "PRD.md"])
    assert runner.execute(run, ask=Responses("CRITIC_PRIVATE"))["status"] == "waiting"
    page.goto(page.url.split("#")[0] + f"#/run/{run.id}")
    page.get_by_label("Full draft").fill("A better draft")
    page.get_by_label("Revision reason").fill("Clarified")
    page.get_by_label("Stop after submitting").check()
    page.get_by_text("Approve revision", exact=True).click()
    expect(page.locator(".outcome .prose")).to_have_text("A better draft")
    if publish:
        page.get_by_text("Compare v0 and v1").click()
        expect(page.locator(".comparison")).to_contain_text("A better draft")
        expect(page.locator(".comparison")).not_to_contain_text("CRITIC_PRIVATE")
    else:
        expect(page.locator("#stage")).not_to_contain_text("CRITIC_PRIVATE")
        expect(page.locator("#stage")).not_to_contain_text("Clarified")


def test_estimate(browser_page, project):
    from test_delphi import DELPHI, build, enforced

    page, service, _ = browser_page
    service._preflight = enforced
    run = build(
        project,
        DELPHI.replace("third: {tool: claude}", "third: {human: true}").replace(
            "max_rounds: 2", "max_rounds: 1"
        ),
    )
    assert runner.execute(run, ask=Responses("98172", "23187"))["status"] == "waiting"
    page.goto(page.url.split("#")[0] + f"#/run/{run.id}")
    number = page.get_by_label("Private estimate", exact=True)
    send = page.get_by_text("Approve estimate", exact=True)
    expect(number).to_be_focused()
    expect(page.locator("#stage")).not_to_contain_text("third")
    expect(page.locator("#stage")).to_contain_text("Return one finite JSON number")
    number.fill("1e101")
    expect(send).to_be_disabled()
    number.fill("11223")
    assert not page.evaluate("sessionStorage.length")
    expect(page.locator("#stage")).not_to_contain_text("98172")
    # Other pages stay up while the server is away. A private estimate does not.
    page.route(f"**/api/runs/{run.id}*", lambda route: route.abort())
    page.get_by_text("Refresh", exact=True).click()
    expect(number).to_have_count(0)
    page.unroute(f"**/api/runs/{run.id}*")
    expect(page.get_by_text("Comitia is not responding", exact=False)).to_have_count(0)
    page.reload()
    expect(number).to_have_value("")
    number.fill("11223")
    send.click()
    expect(page.locator(".outcome .aggregate")).to_have_text("23187")
    assert not page.evaluate("sessionStorage.length")
    for private in ("11223", "98172", "secret", "third"):
        expect(page.locator("#stage")).not_to_contain_text(private)
    assert "11223" not in json.dumps(service.run(str(run.id)))


def test_post_error_does_not_resend(browser_page, project, monkeypatch):
    from test_claims import CLAIM, REVIEW
    from test_runner import prepare

    page, service, _ = browser_page
    run = prepare(project, REVIEW)
    assert runner.execute(run, ask=Responses(CLAIM))["status"] == "done"
    preview = service.post_preview
    attempts = []

    def deliver(ref, payload):
        attempts.append(payload)
        raise web.ApiError(409 if len(attempts) == 1 else 502, "Delivery error")

    monkeypatch.setattr(service, "post", deliver)
    monkeypatch.setattr(
        service,
        "post_preview",
        lambda ref, payload: dict(
            preview(ref, payload),
            pr=42,
            to="github.com/example/docs#42 at abc123",
            can_approve=True,
        ),
    )
    page.goto(page.url.split("#")[0] + f"#/run/{run.id}")
    show = page.get_by_text("Show as Markdown…")
    for i, message in enumerate(("Check the findings", "Verify delivery"), 1):
        show.click()
        expect(page.locator("#stage")).to_contain_text("github.com/example/docs#42 at abc123")
        page.get_by_text("Post this review to PR #42").evaluate("el => {el.click(); el.click()}")
        expect(page.locator("#stage")).to_contain_text(message)
        reset = page.get_by_text("Refresh findings")
        expect(reset).to_be_focused()
        reset.click()
        expect(show).to_be_focused()
        assert len(attempts) == i
        assert attempts[-1]["digest"]


def test_new_delphi_can_switch_to_yaml_before_adding_seats(browser_page):
    page, _, _ = browser_page
    page.goto(page.url.split("#")[0] + "#/recipe/+new")
    page.get_by_label("Name", exact=True).wait_for(timeout=30_000)
    page.get_by_label("Exchange type").select_option("delphi")
    expect(page.get_by_label("Minimum responses")).to_have_value("2")
    expect(page.get_by_text("Delphi needs at least two participants.")).to_be_visible()
    source = page.get_by_role("combobox", name="Source", exact=True)
    expect(source.locator('option[value="lead"]')).to_have_count(0)
    expect(page.locator('[data-output="views"]')).to_contain_text("incompatible")
    page.get_by_role("tab", name="YAML").click()
    assert "minimum: 2" in page.get_by_label("Recipe YAML").input_value()


def test_editor_shadows_builtin_at_current_address(browser_page, project):
    page, _, _ = browser_page
    page.goto(page.url.split("#")[0] + "#/recipe/discussion")
    page.get_by_label("Name", exact=True).wait_for(timeout=30_000)
    for block in ["Editing files", "Writing files through commands"]:
        control = page.get_by_role("checkbox", name=block)
        expect(control).to_be_checked()
        expect(control).to_be_disabled()
    page.get_by_label("Name", exact=True).fill("discussion")
    page.get_by_role("button", name="Save as mine").click()
    confirm(page)
    expect(page.get_by_role("button", name="Delete", exact=True)).to_be_visible(timeout=30_000)
    page.get_by_label("Attempts per turn").fill("3")
    page.get_by_role("button", name="Save", exact=True).click()
    confirm(page)
    expect(page.get_by_text("Saved · discussion", exact=True)).to_be_visible()
    assert "attempts: 3" in (project.root / "recipes/discussion.yml").read_text()
    exchange = page.get_by_label("Exchange type")
    exchange.select_option("debate")
    warning = page.get_by_text("Give at least two speakers", exact=False)
    expect(warning).to_be_visible()
    page.get_by_label("Stance").first.fill("For")
    page.get_by_label("Stance").last.fill("Against")
    expect(warning).to_have_count(0)
    expect(page.get_by_label("Stance").last).to_be_focused()
    exchange.select_option("delphi")
    # Preserve existing text across a switch and let the author clear it.
    notice = page.get_by_text("Clear the stance for", exact=False)
    expect(notice).to_have_count(2)
    page.get_by_label("Stance").first.fill("")
    page.get_by_label("Stance").last.fill("")
    expect(notice).to_have_count(0)
    minimum = page.get_by_label("Minimum responses")
    minimum.fill("3")
    # A draft can request more responses while seats are being added.
    assert minimum.evaluate("field => field.checkValidity()")
    warning = page.get_by_text("Lower Minimum responses", exact=False)
    expect(warning).to_be_visible()
    minimum.fill("2")
    expect(warning).to_have_count(0)
    expect(minimum).to_be_focused()
    exchange.select_option("critique")
    expect(page.get_by_label("Stance")).to_have_count(0)
    page.get_by_role("combobox", name="Reviser", exact=True).select_option("operations")
    exchange.select_option("discussion")
    lead = page.get_by_role("combobox", name="Lead", exact=True)
    lead.select_option("@own")
    source = page.get_by_role("combobox", name="Source", exact=True)
    source.select_option("lead")
    expect(page.get_by_role("combobox", name="Output type", exact=True)).to_have_value("answer")
    lead.select_option("")
    expect(page.locator("[data-output]")).to_contain_text("incompatible")
    participant = page.locator('[data-role="operations"]')
    participant.get_by_text("Remove participant", exact=True).click()
    confirm(page)
    expect(participant).to_have_count(0)


def test_yaml_comments_and_conflicts(browser_page, project):
    from test_binding import DIRECT

    page, _, _ = browser_page
    path = project.write("recipes/manual.yml", "# A comment\n" + DIRECT.rstrip())
    original = path.read_bytes()
    page.goto(page.url.split("#")[0] + "#/recipe/manual")
    page.get_by_label("Name", exact=True).wait_for(timeout=30_000)
    page.get_by_role("tab", name="YAML").click()
    expect(page.get_by_label("Recipe YAML")).to_have_value(original.decode())
    page.get_by_role("tab", name="Form").click()
    with page.expect_response(lambda r: r.request.method == "PUT"):
        page.get_by_role("button", name="Save", exact=True).click()
    expect(page.get_by_text("Saved · manual", exact=True)).to_be_visible()
    assert path.read_bytes() == original
    page.get_by_label("Attempts per turn").fill("3")
    path.write_text("# External\n" + DIRECT)
    page.get_by_role("button", name="Save", exact=True).click()
    confirm(page)
    expect(page.get_by_role("alert")).to_contain_text("Reload or save a copy")
    assert path.read_text().startswith("# External")
    page.get_by_label("Name", exact=True).fill("copy")
    page.get_by_role("button", name="Save", exact=True).click()
    confirm(page)
    expect(page.get_by_role("heading", name="copy", exact=True)).to_be_visible()
    expect(page.get_by_label("Attempts per turn")).to_have_value("3")


def test_save_waits_for_a_tab_switch(browser_page, project):
    from test_binding import DIRECT

    page, _, _ = browser_page
    project.write("recipes/manual.yml", DIRECT)
    page.goto(page.url.split("#")[0] + "#/recipe/manual")
    page.get_by_role("tab", name="YAML").click()
    expect(page.get_by_label("Recipe YAML")).to_be_visible()
    # Save before the server has answered the switch.
    page.evaluate(
        "() => {for (const label of ['Form', 'Save'])"
        " [...document.querySelectorAll('#stage button')]"
        ".find(b => b.textContent === label).click()}"
    )
    expect(page.get_by_text("Saved · manual", exact=True)).to_be_visible()
    expect(page.get_by_role("tab", name="Form")).to_have_attribute("aria-selected", "true")
    expect(page.get_by_label("Attempts per turn")).to_be_visible()
    expect(page.get_by_text("changed during validation")).to_have_count(0)


def test_invalid_form_keeps_original_and_name(browser_page, project):
    from test_binding import DIRECT

    page, _, _ = browser_page
    path = project.write("recipes/manual.yml", "# A comment\n" + DIRECT)
    page.goto(page.url.split("#")[0] + "#/recipe/manual")
    page.get_by_label("Name", exact=True).wait_for(timeout=30_000)
    name = page.get_by_label("Name", exact=True)
    name.fill("copy")
    page.get_by_label("Exchange type").select_option("panel")
    page.get_by_role("tab", name="YAML").click()
    expect(page.locator("dialog .removed").first).to_have_text("-# A comment\n")
    confirm(page, yes=False)
    expect(page.get_by_role("tab", name="Form")).to_have_attribute("aria-selected", "true")
    page.get_by_text("Revert", exact=True).click()
    confirm(page)
    expect(name).to_have_value("manual")
    page.get_by_role("tab", name="YAML").click()
    expect(page.get_by_label("Recipe YAML")).to_have_value(path.read_text())


def test_editor_repairs_and_deletes_invalid_copy(browser_page, project):
    from comitia import recipe

    page, _, _ = browser_page
    path = project.write("recipes/broken.yml", "not: [valid")
    page.goto(page.url.split("#")[0] + "#/recipe/broken")
    page.get_by_label("Name", exact=True).wait_for(timeout=30_000)
    field = page.get_by_label("Recipe YAML")
    expect(field).to_have_value("not: [valid")
    expect(page.get_by_role("alert")).to_be_visible()
    field.fill(recipe.builtins()["discussion"])
    page.get_by_role("tab", name="Form").click()
    page.get_by_label("Exchange type").select_option("delphi")
    page.get_by_label("Reply visibility").select_option("private")
    expect(page.get_by_label("Minimum responses")).to_have_value("2")
    page.get_by_role("button", name="Save", exact=True).click()
    confirm(page)
    expect(page.get_by_text("Saved · broken", exact=True)).to_be_visible()
    assert "minimum: 2" in path.read_text()
    page.get_by_role("button", name="Delete", exact=True).click()
    confirm(page)
    expect(page.get_by_role("heading", name="Recipes", exact=True)).to_be_visible()
    assert not path.exists()


def test_build_and_check_panel(browser_page, project):
    from comitia import api

    page, service, ask = browser_page
    page.goto(page.url.split("#")[0] + "#/recipe/human-council")
    page.get_by_label("Name", exact=True).wait_for(timeout=30_000)
    page.get_by_text("List view", exact=True).click()
    expect(page.locator(".flow.linear")).to_contain_text("Decision")
    page.get_by_role("combobox", name="Authority", exact=True).select_option("moderate")
    expect(page.locator('[data-output="decision"]')).to_contain_text("incompatible")
    page.get_by_role("combobox", name="Authority", exact=True).select_option("decide")
    expect(page.locator('[data-output="decision"]')).not_to_contain_text("incompatible")
    page.once("dialog", lambda d: d.accept("review_count"))
    page.get_by_text("Add parameter", exact=True).click()
    page.get_by_label("review_count · string").fill("previous")
    page.get_by_role("combobox", name="review_count", exact=True).select_option("integer")
    field = page.get_by_label("review_count · integer")
    expect(field).to_have_attribute("type", "number")
    expect(field).to_have_value("")
    page.get_by_text("Remove review_count", exact=True).click()
    expect(field).to_have_count(0)
    page.get_by_label("Name", exact=True).fill("beta-council")
    limit = page.get_by_label("Question limit")
    limit.fill("2")
    flow = page.locator(".flow")
    expect(flow).to_contain_text("Up to 2 questions")
    expect(limit).to_be_focused()
    flow.locator("button").filter(has_text="Decision").first.click()
    expect(page.locator("#lead")).to_be_focused()
    page.get_by_label("Reply visibility").select_option("private")
    page.get_by_role("combobox", name="Synthesizer", exact=True).select_option("@own")
    for key in ["Shared conversation", "Responses"]:
        page.get_by_label(key, exact=True).first.uncheck()
    page.get_by_role("group", name="Synthesizer inputs").get_by_label("Decision").check()
    # The fake preflight cannot enforce this block, so the first plan is refused.
    blocks = page.get_by_role("group", name="Required blocks")
    blocks.get_by_label("Reading outside this project").check()
    page.once("dialog", lambda d: d.accept("notes"))
    page.get_by_text("Add output", exact=True).click()
    expect(page.locator(".flow")).to_contain_text("notes")
    page.get_by_role("tab", name="YAML").click()
    confirm(page)
    expect(page.get_by_label("Recipe YAML")).to_be_visible()
    page.evaluate("""() => {
        const read = window.fetch
        window.fetch = async (path,...args) => {
            if (path !== "/api/check") return read(path,...args)
            window.fetch = read
            const response=await read(path,...args)
            return new Promise(resolve => {
                window.releaseCheck = () => resolve(response)
                document.body.dataset.check = "held"
            })
        }
    }""")
    page.get_by_label("Run goal").fill("Old inputs")
    page.get_by_text("Save and check", exact=True).click()
    expect(page.locator("body")).to_have_attribute("data-check", "held")
    page.get_by_label("Run goal").fill("Check the rollout")
    page.evaluate("async () => {window.releaseCheck(); await new Promise(requestAnimationFrame)}")
    expect(page.get_by_text("Approve and run", exact=True)).to_have_count(0)
    page.get_by_text("Save and check", exact=True).click()
    expect(page.get_by_text("Approve and run", exact=True)).to_be_disabled()
    assert not service.runs()["runs"]
    from test_delphi import enforced

    service._preflight = enforced
    page.get_by_text("Save and check", exact=True).click()
    expect(page.get_by_text("Approve and run", exact=True)).to_be_enabled()
    assert not service.runs()["runs"]
    loaded = api.load(project.root, "beta-council")
    assert loaded.exchange.max_rounds == 2 and loaded.exchange.visibility == "private"
    assert loaded.synthesizer.inputs == ("goal", "verdict")
    assert loaded.outputs["notes"].source == "synthesizer"
    ask.scripts["synthesizer"] = Responses('{"notes":"Separate summary"}')
    page.get_by_text("Approve and run", exact=True).click()
    page.get_by_text("End discussion", exact=True).click()
    page.get_by_label("Decision", exact=True).fill("Stay internal")
    page.get_by_text("Approve decision", exact=True).click()
    expect(page.locator(".outcome .prose")).to_have_text("Stay internal")
    expect(page.locator(".exchange")).to_contain_text("Separate summary")


@pytest.mark.parametrize("strict", [True, False])
def test_browser_confirms_remaining_work_before_resuming(browser_page, project, strict):
    from test_runner import prepare

    page, _service, ask = browser_page
    run = prepare(project)
    run.update_state(status="stopped")
    ask.scripts["reader"] = Responses("resumed")
    page.goto(page.url.split("#")[0] + f"#/run/{run.id}")
    resume = page.get_by_text("Resume", exact=True)
    if strict:
        project.write(".comitia.yml", "approval: strict")
        resume.click()
        words = confirm(page, yes=False)
        expect(resume).to_be_enabled()
        assert "May run: answer from reader" in words and "At most 2" in words
        assert run.read_state()["status"] == "stopped"
    with page.expect_response(
        lambda r: r.url.endswith("/resume") and r.request.method == "POST"
    ) as saved:
        resume.click()
        if strict:
            confirm(page)
    assert saved.value.ok and run.read_state()["status"] == "done"


def test_linked_recipes_directory_keeps_new_run_usable(browser_page, project):
    page, _, ask = browser_page
    ask.scripts["expert"] = Responses("Check reconnect")
    project.write("recipes/second-opinion.yml", "broken: override")
    project.link_recipes()
    page.reload()
    expect(page.get_by_text("Only built-in recipes", exact=False)).to_be_visible()
    page.get_by_role("combobox", name="Recipe").select_option("second-opinion")
    page.get_by_placeholder("What should we decide or produce?").fill("What is missing?")
    page.get_by_text("Show the plan", exact=True).click()
    page.get_by_text("Approve and run", exact=True).click()
    page.get_by_text("Run it again", exact=True).click()
    expect(page.get_by_role("combobox", name="Recipe")).to_have_value("second-opinion")
    assert len(ask.scripts["expert"].prompts) == 1
    page.goto(page.url.split("#")[0] + "#/recipes")
    expect(page.get_by_text("Only built-in recipes", exact=False)).to_be_visible()
    page.get_by_role("link", name="second-opinion", exact=True).click()
    expect(page.get_by_role("tab", name="YAML")).to_be_visible(timeout=30_000)


def test_new_run_refuses_to_round_large_integers(browser_page):
    page, _, _ = browser_page
    page.get_by_placeholder("What should we decide or produce?").fill("Review this item")
    page.get_by_text("Prior runs and parameters", exact=True).click()
    page.get_by_label("Parameters · JSON").fill('{"issue":9007199254740993}')
    page.get_by_text("Show the plan", exact=True).click()
    expect(page.locator("#stage")).to_contain_text("Use the CLI for large integers")


def test_new_run_does_not_offer_an_integration_prior(browser_page, project):
    from uuid import uuid4

    from test_claims import CLAIM, REVIEW
    from test_integration_usage import checked
    from test_runner import prepare

    from comitia import service

    page, _, _ = browser_page
    project.write("recipes/review.yml", REVIEW)
    special = service.start(*checked(project, uuid4().hex), lambda _: "terminal")
    ordinary = prepare(project, REVIEW, material=[project.root / "PRD.md"])
    for run in special, ordinary:
        assert runner.execute(run, ask=Responses(CLAIM))["status"] == "done"
    page.reload()
    page.get_by_text("Prior runs and parameters", exact=True).click()
    prior = page.get_by_role("combobox", name="Prior run")
    expect(prior.locator(f'option[value="{ordinary.id}"]')).to_have_count(1)
    expect(prior.locator(f'option[value="{special.id}"]')).to_have_count(0, timeout=1500)


def test_browser_startup_stop(browser_page, project):
    from concurrent.futures import ThreadPoolExecutor

    from test_runner import prepare

    page, _, _ = browser_page
    run = prepare(project)
    ready, release = threading.Event(), threading.Event()

    def preflight(_):
        ready.set()
        assert release.wait(15)

    ask = Responses("paid")
    with ThreadPoolExecutor(1) as pool:
        worker = pool.submit(runner.execute, run, ask=ask, before_start=preflight)
        try:
            assert ready.wait(5)
            page.goto(page.url.split("#")[0] + f"#/run/{run.id}")
            with page.expect_response(lambda r: r.url.endswith("/stop") and r.status == 200):
                page.get_by_role("button", name="Stop", exact=True).click(timeout=3500)
        finally:
            release.set()
        assert worker.result()["status"] == "stopped"
        assert not ask.prompts


def test_blocked_editor_scan_timeout_and_recovery(browser_page, project, monkeypatch):
    """Hold a real directory enumeration pending across the browser's full deadline."""
    import os

    from comitia import catalog

    page, _, _ = browser_page
    blocked = project.write("offline/reader/instructions.md", "Review").parent.parent
    started = threading.Event()
    release = threading.Event()
    original = os.scandir

    def scandir(path):
        if path == blocked:
            started.set()
            assert release.wait(40)
        return original(path)

    monkeypatch.setattr(catalog, "tools", lambda *args, **kwargs: [])
    monkeypatch.setattr(os, "scandir", scandir)
    stage = page.locator("#stage")
    try:
        base = page.url.split("#")[0]
        page.goto("about:blank")
        page.goto(base + "#/new")
        expect(page.get_by_role("combobox", name="Recipe")).to_be_visible()
        page.get_by_role("link", name="Recipes", exact=True).click()
        expect(stage).to_contain_text("human-council")
        assert not started.is_set()
        page.get_by_role("link", name="New recipe").click()
        expect(stage.get_by_role("status")).to_contain_text("Loading recipe")
        assert started.wait(4)
        expect(stage.get_by_role("alert")).to_contain_text("timed out", timeout=22_000)
        page.get_by_role("link", name="Setup").click()
        expect(stage).to_contain_text("Version")
        page.get_by_role("link", name="Recipes", exact=True).click()
        page.get_by_role("link", name="New recipe").click()
        expect(stage.get_by_role("alert")).to_contain_text("still running")
    finally:
        release.set()
    page.get_by_role("button", name="Retry", exact=True).click()
    expect(page.get_by_label("Name", exact=True)).to_be_visible()
    expect(page.locator("option[value='offline/reader']")).to_have_count(1)


def test_sidebar_failure_does_not_disable_navigation(browser_page):
    page, _, _ = browser_page
    page.route("**/api/workspace", lambda route: route.abort(), times=1)
    page.reload()
    retry = page.get_by_role("button", name="Retry project")
    expect(retry).to_be_visible()
    page.get_by_role("link", name="Recipes", exact=True).click()
    expect(page.locator("#stage")).to_contain_text("human-council")
    retry.click()
    expect(page.locator("#project-root")).to_contain_text("proj")
    expect(retry).to_have_count(0)
    expect(page.locator("#stage")).to_contain_text("human-council")


def finished_review(project, count=3):
    from test_claims import REVIEW
    from test_runner import prepare

    claims = [
        {"title": f"issue {n}", "severity": "blocker" if n % 3 == 1 else "advice"}
        for n in range(1, count + 1)
    ]
    run = prepare(project, REVIEW)
    assert runner.execute(run, ask=Responses(json.dumps(claims)))["status"] == "done"
    return run


def test_new_run_keeps_what_was_written(browser_page):
    page, service, _ = browser_page
    goal = page.get_by_placeholder("What should we decide or produce?")
    goal.fill("How do we move the queue?")
    page.get_by_text("Let them discuss").click()
    page.get_by_role("link", name="Recipes", exact=True).click()
    expect(page.get_by_role("heading", name="Recipes", exact=True)).to_be_visible()
    page.get_by_role("link", name="New run", exact=True).click()
    expect(goal).to_have_value("How do we move the queue?")
    expect(page.locator('[data-mode="discussion"]')).to_have_attribute("aria-pressed", "true")
    page.reload()
    expect(goal).to_have_value("How do we move the queue?")
    page.get_by_text("Start over", exact=True).click()
    expect(goal).to_have_value("")
    expect(page.get_by_role("combobox", name="Recipe")).to_be_visible()
    # An empty form says what is missing and puts the cursor there.
    page.get_by_text("Run now", exact=True).click()
    expect(page.get_by_role("alert")).to_contain_text("Say what you need")
    expect(goal).to_be_focused()
    assert not service.runs()["runs"]
    goal.fill("Start me")
    page.get_by_role("combobox", name="Recipe").select_option("human-council")
    page.get_by_text("Run now", exact=True).click()
    expect(page.get_by_label("Message", exact=True)).to_be_visible()
    page.get_by_role("link", name="New run", exact=True).click()
    expect(goal).to_have_value("")


def test_recipe_edits_survive_leaving(browser_page, project):
    from test_binding import DIRECT

    page, _, _ = browser_page
    path = project.write("recipes/manual.yml", DIRECT)
    address = page.url.split("#")[0]
    page.goto(address + "#/recipe/manual")
    attempts = page.get_by_label("Attempts per turn")
    attempts.fill("3")
    page.get_by_role("link", name="Runs", exact=True).click()
    page.goto(address + "#/recipe/manual")
    expect(attempts).to_have_value("3")
    expect(page.locator("#stage")).to_contain_text("Unsaved changes, kept from before")
    # The edits belong to the file they started from, so an outside change still wins.
    path.write_text("# External\n" + DIRECT)
    page.reload()
    expect(attempts).to_have_value("3")
    page.get_by_role("button", name="Save", exact=True).click()
    confirm(page)
    expect(page.get_by_role("alert")).to_contain_text("Reload or save a copy")
    assert path.read_text().startswith("# External")
    page.get_by_role("button", name="Reload", exact=True).click()
    confirm(page)
    expect(attempts).to_have_value("2")
    attempts.fill("4")
    page.get_by_role("button", name="Revert", exact=True).click()
    assert "Discard your edits?" in confirm(page)
    expect(attempts).to_have_value("2")
    page.get_by_label("When to use it").fill("Before a release")
    page.get_by_role("button", name="Save", exact=True).click()
    confirm(page)
    expect(page.get_by_text("Saved · manual", exact=True)).to_be_visible()
    page.get_by_role("link", name="Recipes", exact=True).click()
    row = page.locator(".recipe-row").filter(has_text="manual")
    expect(row).to_contain_text("Before a release")
    assert page.evaluate("sessionStorage.length") == 0


@pytest.mark.parametrize("action", ["Dismiss", "Close"])
def test_a_decision_can_be_undone(browser_page, project, action):
    page, service, _ = browser_page
    run = finished_review(project)
    open_run(page, run)
    status = lambda n: service.run(str(run.id))["report"]["findings"][n]["status"]  # noqa: E731
    page.get_by_text(action, exact=True).first.click()
    toast = page.locator("#toast")
    toast.get_by_text("Undo", exact=True).click()
    first = page.locator('[data-finding="F1"]')
    expect(first.locator("> summary")).to_be_focused()
    expect(first).to_have_attribute("open", "")
    assert status(0) == "open"
    first.get_by_text(action, exact=True).click()
    expect(page.locator('[data-finding="F2"]')).to_have_attribute("open", "")
    page.reload()
    # The row offers the same way back long after the message is gone.
    page.locator('[data-finding="F1"] > summary').click()
    page.get_by_text("Reopen", exact=True).click()
    expect(page.locator('[data-finding="F1"] > summary')).to_be_focused()
    assert status(0) == "open"
    # Undo works after leaving the run as well.
    page.locator('[data-finding="F1"]').get_by_text(action, exact=True).click()
    page.get_by_role("link", name="Runs", exact=True).click()
    toast.get_by_text("Undo", exact=True).click()
    expect(toast).to_contain_text("F1 in run 1 is open again.")
    assert status(0) == "open"


def test_settling_a_finding_keeps_the_page_and_other_notes(browser_page, project):
    page, service, _ = browser_page
    run = finished_review(project)
    open_run(page, run)
    page.locator('[data-finding="F2"] > summary').click()
    other = page.get_by_label("Note or reason for F2")
    other.fill("half a thought")
    page.evaluate(
        """() => {
        window.blanks = 0
        new MutationObserver(() => {
            if (!document.querySelector(".finding")) window.blanks++
        }).observe(document.getElementById("stage"), {childList:true, subtree:true})
    }"""
    )
    page.locator('[data-finding="F1"]').get_by_text("Close", exact=True).click()
    expect(page.locator('[data-finding="F1"] .tag.resolved')).to_be_visible()
    expect(other).to_have_value("half a thought")
    assert page.evaluate("window.blanks") == 0
    page.reload()
    # The next open finding opens by itself, with the note as it was.
    expect(other).to_have_value("half a thought")
    other.press("Enter")
    expect(page.locator('[data-finding="F2"]')).to_contain_text("Note · half a thought")
    expect(other).to_have_value("")
    expect(other).to_be_focused()
    assert service.run(str(run.id))["report"]["findings"][1]["notes"]
    assert page.evaluate("sessionStorage.length") == 0


@pytest.mark.parametrize("button,path", [("Add note", "note"), ("Close", "close")])
def test_words_typed_while_a_note_is_sent_are_kept(browser_page, project, button, path):
    page, _, _ = browser_page
    run = finished_review(project)
    open_run(page, run)
    held = []
    page.route(f"**/findings/F1/{path}", held.append)
    words = page.get_by_label("Note or reason for F1")
    words.fill("sent already")
    with page.expect_request(f"**/findings/F1/{path}"):
        page.locator('[data-finding="F1"]').get_by_text(button, exact=True).click()
    words.fill("still writing")
    held[0].continue_()
    expect(page.locator('[data-finding="F1"]')).to_contain_text("· sent already")
    expect(words).to_have_value("still writing")


def test_decisions_made_in_a_row_are_all_saved(browser_page, project):
    page, service, _ = browser_page
    run = finished_review(project)
    open_run(page, run)
    held = []
    page.route("**/findings/F1/close", held.append)
    page.locator('[data-finding="F2"] > summary').click()
    with page.expect_request("**/findings/F1/close"):
        page.locator('[data-finding="F1"]').get_by_text("Close", exact=True).click()
    page.locator('[data-finding="F2"]').get_by_text("Dismiss", exact=True).click()
    held[0].continue_()
    expect(page.locator('[data-finding="F1"] .tag.resolved')).to_be_visible()
    expect(page.locator('[data-finding="F2"]')).to_have_class("finding dismissed advice")
    expect(page.locator('[data-finding="F3"]')).to_have_attribute("open", "")
    found = service.run(str(run.id))["report"]["findings"]
    assert [f["status"] for f in found] == ["resolved", "dismissed", "open"]


def test_a_stopped_server_keeps_the_page(browser_page, project):
    page, _, _ = browser_page
    run = finished_review(project)
    open_run(page, run)
    page.get_by_label("Note or reason for F1").fill("typed before the stop")
    page.route("**/api/**", lambda route: route.abort())
    page.locator('[data-finding="F1"]').get_by_text("Close", exact=True).click()
    lost = page.get_by_role("alert")
    expect(lost).to_contain_text("Comitia is not responding. If you stopped it, run comitia ui")
    expect(page.locator(".finding")).to_have_count(3)
    expect(page.get_by_label("Note or reason for F1")).to_have_value("typed before the stop")
    page.unroute("**/api/**")
    page.get_by_text("Try again", exact=True).click()
    expect(lost).to_have_count(0)
    page.locator('[data-finding="F1"]').get_by_text("Close", exact=True).click()
    expect(page.locator('[data-finding="F1"]')).to_contain_text("typed before the stop")
    page.get_by_role("link", name="Recipes", exact=True).click()
    page.route("**/api/**", lambda route: route.abort())
    page.get_by_role("link", name="Runs", exact=True).click()
    expect(page.locator("#stage")).to_contain_text("Comitia is not responding")


def test_many_findings_start_with_the_summary_and_filter(browser_page, project):
    from test_claims import REVIEW
    from test_runner import prepare

    page, _, _ = browser_page
    claims = [
        {"title": f"issue {n}", "severity": "blocker" if n < 3 else "advice"} for n in range(1, 8)
    ]
    spec = REVIEW.replace("outputs:", "synthesizer: {tool: claude, inputs: [claims]}\noutputs:")
    spec = spec.rstrip().replace("source: participants", "source: participants, primary: true")
    run = prepare(project, spec + "\n  verdict: {type: summary, source: synthesizer}\n")
    ask = ByRole(
        reader=Responses(json.dumps(claims)),
        synthesizer=Responses('{"verdict":"Two blockers come first."}'),
    )
    assert runner.execute(run, ask=ask)["status"] == "done"
    open_run(page, run)
    expect(page.locator(".result h2")).to_have_text(["Verdict", "Views"])
    digest = page.get_by_role("group", name="Findings at a glance")
    expect(digest).to_contain_text("7 findings")
    shown = page.locator(".finding:visible")
    digest.get_by_text("2 open blockers").click()
    expect(shown).to_have_count(2)
    severity = page.get_by_role("group", name="Finding severity")
    expect(severity.get_by_role("button")).to_have_text(["All 7", "Blockers 2", "Advice 5"])
    severity.get_by_text("Advice").click()
    expect(shown).to_have_count(5)
    severity.get_by_text("All").click()
    expect(shown).to_have_count(7)


def test_a_long_debate_can_be_folded(browser_page, project):
    from test_runner import prepare

    page, _, ask = browser_page
    run = prepare(
        project,
        """participants:
  delivery: {tool: codex, stance: Ship soon}
  reliability: {tool: claude, stance: Wait for tests}
exchange: {type: debate, visibility: shared}
outputs:
  notes: {type: transcript, source: exchange}
""",
    )
    ask.scripts.update(delivery=Responses("1", "2", "3"), reliability=Responses("4", "5", "6"))
    assert runner.execute(run, ask=ask)["status"] == "done"
    open_run(page, run)
    rounds = page.get_by_role("navigation", name="Rounds")
    expect(page.locator("article:visible")).to_have_count(6)
    rounds.get_by_text("Collapse all").click()
    expect(page.locator("article:visible")).to_have_count(0)
    rounds.get_by_text("Rebuttal").click()
    expect(page.locator("article:visible .prose")).to_have_text(["2", "5"])
    expect(page.get_by_role("button", name="Copy the turn from delivery")).to_have_count(1)
    rounds.get_by_text("Collapse all").click()
    rounds.get_by_text("Expand all").click()
    expect(page.locator("article:visible")).to_have_count(6)


def test_titles_answers_and_comparison(browser_page, project):
    from test_runner import prepare

    page, _, _ = browser_page
    runs = []
    for goal, answer in [("Which cache?", "Use **Redis**."), ("Which queue?", "Use SQS.")]:
        runs.append(prepare(project, goal=goal))
        assert runner.execute(runs[-1], ask=Responses(answer))["status"] == "done"
    name = " · comitia · " + project.root.name
    open_run(page, runs[0])
    expect(page).to_have_title("Which cache?" + name)
    page.context.grant_permissions(["clipboard-read", "clipboard-write"])
    page.get_by_role("button", name="Copy the answer from reader").click()
    assert page.evaluate("navigator.clipboard.readText()") == "Use **Redis**."
    page.goto(page.url.split("#")[0] + "#/compare/1/2")
    expect(page).to_have_title("Run 1 and run 2" + name)
    expect(page.locator(".conclusion .prose")).to_have_text(["Use Redis.", "Use SQS."])
    long = "First line of a long goal\n\n" + "More detail. " * 30
    run = prepare(project, goal=long)
    assert runner.execute(run, ask=Responses("bad", "bad"))["status"] == "done"
    open_run(page, run)
    expect(page.locator("h1")).to_have_text("First line of a long goal")
    expect(page.locator('[data-section="goal"]')).to_contain_text("More detail.")


def test_a_finished_run_marks_a_background_tab(browser_page, project):
    from test_runner import prepare

    page, _, _ = browser_page
    run = prepare(project)
    run.update_state(status="running", pid=1)
    page.add_init_script(
        """Object.defineProperty(document, "hidden", {get: () => window.away === true})"""
    )
    page.reload()
    open_run(page, run)
    expect(page.locator("#stage")).to_contain_text("This page follows the run")
    page.evaluate("window.away = true")
    run.update_state(status="starting")
    assert runner.execute(run, ask=Responses("answer"))["status"] == "done"
    expect(page).to_have_title("● go · comitia · " + project.root.name)
    page.evaluate("""() => {
        window.away = false
        document.dispatchEvent(new Event("visibilitychange"))
    }""")
    expect(page).to_have_title("go · comitia · " + project.root.name)


def test_keyboard_reaches_the_content_first(browser_page):
    page, _, _ = browser_page
    page.reload()
    page.get_by_role("combobox", name="Recipe").wait_for()
    page.keyboard.press("Tab")
    skip = page.get_by_role("button", name="Skip to content")
    expect(skip).to_be_focused()
    skip.press("Enter")
    expect(page.locator("#stage")).to_be_focused()


# -- chat ------------------------------------------------------------------------------


class Agents:
    """Agents that answer when the test lets them."""

    def __init__(self, **answers):
        self.said = {who: Responses(*lines) for who, lines in answers.items()}
        self.gates = {who: threading.Event() for who in answers}
        for gate in self.gates.values():
            gate.set()

    def __call__(self, request, cancel):
        who = request.prompt.split()[1]
        while not self.gates[who].wait(0.02):
            if cancel.is_set():
                return api.AskResult(
                    status=api.AskStatus.CANCELLED,
                    duration_seconds=1,
                    provenance=api.CliProvenance(
                        tool=request.backend.tool, installed_version="1.0.0"
                    ),
                    delivery="prompt",
                )
        return self.said[who](request, cancel)

    def asked(self, who):
        return len(self.said[who].prompts)


@pytest.fixture
def chat_page(browser_page, monkeypatch):
    page, service, _ = browser_page
    installed = {"claude": "Claude Code", "codex": "Codex CLI"}
    monkeypatch.setattr(
        catalog,
        "tools",
        lambda *args, **kwargs: [
            {
                "id": tool,
                "name": name,
                "installed": True,
                "models": [{"id": tool + "-large", "tier": None, "family": None}],
                "takes_model": True,
                "effort_requires_model": False,
                "efforts": ["low", "high"],
            }
            for tool, name in installed.items()
        ],
    )
    agents = Agents(
        claude=[f"Claude says {n}" for n in range(1, 9)],
        codex=[f"Codex says {n}" for n in range(1, 9)],
    )
    workers = []

    def spawn(folder):
        workers.append(
            threading.Thread(target=runner.execute, args=(folder,), kwargs={"ask": agents})
        )
        workers[-1].start()

    monkeypatch.setattr(service, "_spawn", spawn)
    page.goto(page.url.split("#")[0] + "#/chat")
    expect(message(page)).to_be_visible()
    yield page, service, agents
    for gate in agents.gates.values():
        gate.set()
    for worker in workers:
        worker.join()


def message(page):
    return page.get_by_label("Message", exact=True)


def answer(page, who, turn=-1):
    return page.locator(".exchange-turn").nth(turn).locator(f'[data-who="{who}"]')


def send(page, words):
    message(page).fill(words)
    message(page).press("Enter")


def test_chat_from_the_first_message_to_a_follow_up(chat_page):
    page, service, agents = chat_page
    agents.gates["claude"].clear()
    send(page, "Which cache?\nWe have Redis.")
    expect(page).to_have_url(re.compile("#/chat/1$"))
    expect(page).to_have_title("Which cache? · comitia · " + service.root.name)
    # Each agent has its own place, whoever answers first.
    expect(answer(page, "codex")).to_contain_text("Codex says 1")
    expect(page.get_by_text("claude is answering")).to_be_visible()
    agents.gates["claude"].set()
    expect(answer(page, "claude")).to_contain_text("Claude says 1")
    assert page.locator(".answer strong").all_inner_texts() == ["claude", "codex"]
    expect(message(page)).to_be_focused()
    # A mention picks who answers, and the choice stays for the next message.
    message(page).press_sequentially("@cod")
    message(page).press("Tab")
    message(page).press_sequentially("Why?")
    message(page).press("Enter")
    expect(answer(page, "codex")).to_contain_text("Codex says 2")
    send(page, "And then?")
    expect(answer(page, "codex")).to_contain_text("Codex says 3")
    assert (agents.asked("claude"), agents.asked("codex")) == (1, 3)
    assert "Claude says 1" in agents.said["codex"].prompts[1]
    page.get_by_role("button", name="Reply only to claude").click()
    send(page, "You?")
    expect(answer(page, "claude")).to_contain_text("Claude says 2")
    page.get_by_text("Reply to each other", exact=True).click()
    expect(page.get_by_role("button", name="Everyone")).to_have_attribute("aria-pressed", "true")
    message(page).press("Enter")
    expect(answer(page, "claude")).to_contain_text("Claude says 3")
    page.reload()
    expect(page.locator(".exchange-turn")).to_have_count(5)
    expect(page.locator(".bubble").first).to_contain_text("We have Redis.")


def test_a_message_written_while_agents_work_waits_for_them(chat_page):
    page, _, agents = chat_page
    agents.gates["claude"].clear()
    send(page, "First")
    expect(answer(page, "codex")).to_contain_text("Codex says 1")
    send(page, "Second")
    held = page.locator(".held")
    expect(held).to_contain_text("Second")
    send(page, "Third")
    expect(held).to_contain_text("Third")
    held.get_by_text("Edit").click()
    expect(message(page)).to_have_value("Second\n\nThird")
    message(page).press("Enter")
    # Reloading does not lose it, and does not send it behind this person's back either.
    page.reload()
    expect(message(page)).to_have_value("Second\n\nThird")
    message(page).press("Enter")
    expect(held).to_be_visible()
    assert agents.asked("codex") == 1
    agents.gates["claude"].set()
    expect(answer(page, "codex")).to_contain_text("Codex says 2")
    expect(page.locator(".exchange-turn")).to_have_count(2)
    expect(held).to_have_count(0)
    expect(message(page)).to_have_value("")
    assert (agents.asked("claude"), agents.asked("codex")) == (2, 2)


def test_messages_held_for_different_agents_stay_apart(chat_page):
    page, service, agents = chat_page
    agents.gates["claude"].clear()
    send(page, "First")
    expect(answer(page, "codex")).to_contain_text("Codex says 1")
    for words in ("@claude One", "@codex Two", "@codex Three"):
        send(page, words)
    held = page.locator(".held")
    expect(held).to_have_count(2)
    expect(held.nth(1)).to_contain_text("Three")
    agents.gates["claude"].set()
    expect(page.locator(".exchange-turn")).to_have_count(3)
    expect(held).to_have_count(0)
    expect(answer(page, "codex")).to_contain_text("Codex says 2")
    asked = [(entry["question"], entry["to"]) for entry in service.chat("1")["rounds"]]
    assert asked == [
        ("First", ["claude", "codex"]),
        ("One", ["claude"]),
        ("Two\n\nThree", ["codex"]),
    ]


@pytest.mark.parametrize("after", ["reload", "stop"])
def test_messages_that_come_back_keep_their_agents(chat_page, after):
    page, service, agents = chat_page
    agents.gates["claude"].clear()
    send(page, "First")
    expect(answer(page, "codex")).to_contain_text("Codex says 1")
    for words in ("@claude One", "@codex Two"):
        send(page, words)
    held = page.locator(".held")
    expect(held).to_have_count(2)
    if after == "reload":
        page.reload()
    else:
        page.get_by_role("button", name="Stop", exact=True).click()
    expect(message(page)).to_have_value("Two")
    expect(page.locator('[data-to="codex"]')).to_have_attribute("aria-pressed", "true")
    expect(held).to_have_count(1)
    expect(held).to_contain_text("To claude")
    expect(held).to_contain_text("Not sent.")
    # Words for other agents are never mixed in, also when asked to edit both.
    held.get_by_role("button", name="Edit").click()
    expect(page.get_by_role("alert")).to_contain_text("for other agents")
    expect(message(page)).to_have_value("Two")
    agents.gates["claude"].set()
    if after == "reload":
        expect(answer(page, "claude")).to_contain_text("Claude says 1")
    message(page).press("Enter")
    expect(answer(page, "codex")).to_contain_text("Codex says 2")
    expect(held).to_have_count(1)
    held.get_by_role("button", name="Send to claude").click()
    expect(answer(page, "claude")).to_contain_text("Claude says")
    expect(held).to_have_count(0)
    asked = [(entry["question"], entry["to"]) for entry in service.chat("1")["rounds"]]
    assert asked[1:] == [("Two", ["codex"]), ("One", ["claude"])]


@pytest.mark.parametrize("strict", [False, True])
def test_the_first_message_goes_only_to_the_agent_it_names(chat_page, project, strict):
    page, service, agents = chat_page
    if strict:
        project.write(".comitia.yml", "approval: strict")
    message(page).fill("@codex Just you")
    page.get_by_role("link", name="Runs", exact=True).click()
    page.get_by_role("link", name="New chat", exact=True).click()
    expect(message(page)).to_have_value("Just you")
    expect(page.locator('[data-to="codex"]')).to_have_attribute("aria-pressed", "true")
    message(page).press("Enter")
    if strict:
        page.get_by_text("Approve and run", exact=True).click()
    expect(answer(page, "codex")).to_contain_text("Codex says 1")
    assert service.chat("1")["rounds"][0]["to"] == ["codex"]
    assert len(service.chat("1")["members"]) == 2
    # A draft in a chat remembers who it is for as well.
    message(page).fill("@claude And you")
    page.reload()
    expect(message(page)).to_have_value("And you")
    if not strict:
        message(page).press("Enter")
        expect(answer(page, "claude")).to_contain_text("Claude says 1")
        assert (agents.asked("claude"), agents.asked("codex")) == (1, 1)


def test_stop_ask_again_finish_and_continue(chat_page):
    page, _, agents = chat_page
    agents.gates["claude"].clear()
    send(page, "Which cache?")
    expect(answer(page, "codex")).to_contain_text("Codex says 1")
    page.get_by_role("button", name="Stop", exact=True).click()
    expect(answer(page, "claude")).to_contain_text("Stopped before answering.")
    agents.gates["claude"].set()
    answer(page, "claude").get_by_text("Ask again").click()
    expect(answer(page, "claude")).to_contain_text("Claude says 1")
    assert agents.asked("codex") == 1
    page.get_by_role("button", name="Finish", exact=True).click()
    dialog = page.locator("dialog.ask")
    dialog.get_by_role("button", name="Finish").click()
    expect(dialog).to_be_visible()
    dialog.get_by_label("What did you decide?").fill("Redis")
    confirm(page)
    expect(page.locator(".closing")).to_contain_text("Redis")
    expect(message(page)).to_be_hidden()
    page.get_by_role("link", name="Details").click()
    expect(page.locator(".outcome .prose")).to_have_text("Redis")
    page.get_by_role("link", name="Open chat").click()
    page.get_by_role("button", name="Continue in a new chat").click()
    expect(page.locator(".writer .chip")).to_contain_text("Run 1")
    send(page, "What about eviction?")
    expect(page).to_have_url(re.compile("#/chat/2$"))
    expect(answer(page, "claude")).to_contain_text("Claude says 2")
    expect(page.get_by_role("link", name="About run 1")).to_be_visible()
    assert "Claude says 1" in agents.said["claude"].prompts[-1]


def test_words_survive_a_lost_connection(chat_page):
    page, _, agents = chat_page
    send(page, "First")
    expect(answer(page, "claude")).to_contain_text("Claude says 1")
    say = "**/api/chats/1/say"
    page.route(say, lambda route: route.abort(), times=1)
    send(page, "Second")
    expect(page.get_by_role("alert")).to_contain_text("Comitia is not responding")
    expect(message(page)).to_have_value("Second")
    expect(page.locator(".exchange-turn")).to_have_count(1)

    def delivered_but_unanswered(route):
        route.fetch()
        route.abort()

    page.route(say, delivered_but_unanswered, times=1)
    message(page).press("Enter")
    # The record shows that the message arrived, so nobody is asked to send it again.
    expect(answer(page, "claude")).to_contain_text("Claude says 2")
    expect(message(page)).to_have_value("")
    expect(page.get_by_role("alert")).to_have_count(0)
    assert agents.asked("claude") == 2


@pytest.mark.parametrize("theirs", ["From elsewhere", "Second"])
def test_words_survive_a_message_from_another_tab(chat_page, theirs):
    page, service, _ = chat_page
    send(page, "First")
    # While an agent works the page refreshes every second, and would see the other message in time.
    expect(page.get_by_role("button", name="Reply to each other")).to_be_visible()
    request = service.chat("1")["request"]["id"]
    other = {"question": theirs, "to": ["codex"]}
    service.say("1", {"request_id": request, "message": other})
    send(page, "Second")
    expect(page.get_by_role("alert")).to_contain_text("Your message was not sent")
    expect(message(page)).to_have_value("Second")
    expect(page.locator(".exchange-turn").nth(1)).to_contain_text(theirs)
    expect(answer(page, "codex")).to_contain_text("Codex says 2")
    message(page).press("Enter")
    expect(answer(page, "claude")).to_contain_text("Claude says 2")
    expect(page.get_by_role("alert")).to_have_count(0)


def test_each_message_stays_until_its_own_request_is_done(chat_page):
    page, service, _ = chat_page
    send(page, "First")
    expect(page.get_by_role("button", name="Reply to each other")).to_be_visible()
    replies, asked = [], []

    def slow(route):
        # The message arrives, and the page hears about it much later.
        asked.append(route.request.post_data_json["message"]["question"])
        replies.append((route, route.fetch()))

    def until(ready):
        for _ in range(100):
            if ready():
                return
            page.wait_for_timeout(50)
        raise AssertionError((asked, service.chat("1")))

    def hear(number):
        route, response = replies[number]
        route.fulfill(response=response)

    page.route("**/api/chats/1/say", slow)
    send(page, "@claude Two")
    send(page, "@codex Three")
    until(lambda: replies and service.chat("1")["turn"] == "you")
    hear(0)
    until(lambda: len(replies) == 2)
    # The first request is over. The second one still owns its message.
    page.wait_for_timeout(300)
    expect(page.locator(".exchange-turn")).to_have_count(3)
    send(page, "@claude Four")
    expect(page.locator(".held")).to_contain_text("Four")
    page.wait_for_timeout(300)
    assert asked == ["Two", "Three"]
    hear(1)
    until(lambda: len(replies) == 3)
    hear(2)
    expect(page.locator(".held")).to_have_count(0)
    expect(page.locator(".exchange-turn")).to_have_count(4)
    questions = [(entry["question"], entry["to"]) for entry in service.chat("1")["rounds"]]
    assert questions[1:] == [("Two", ["claude"]), ("Three", ["codex"]), ("Four", ["claude"])]


def test_a_message_that_arrived_after_leaving_does_not_come_back(chat_page):
    page, service, _ = chat_page
    send(page, "First")
    expect(page.get_by_role("button", name="Reply to each other")).to_be_visible()
    arrived = []
    page.route("**/api/chats/1/say", lambda route: arrived.append(route.fetch()))
    send(page, "Second")
    while not arrived:
        page.wait_for_timeout(50)
    page.get_by_role("link", name="Runs", exact=True).click()
    page.get_by_role("main").get_by_role("link", name="First").click()
    expect(answer(page, "claude", 1)).to_contain_text("Claude says 2")
    expect(message(page)).to_have_value("")
    assert len(service.chat("1")["rounds"]) == 2


def test_a_reload_keeps_words_that_wait_for_a_confirmation(chat_page, project):
    page, _, agents = chat_page
    send(page, "First")
    expect(page.get_by_role("button", name="Reply to each other")).to_be_visible()
    project.write(".comitia.yml", "approval: strict")
    page.reload()
    send(page, "@codex Second")
    expect(page.get_by_role("dialog")).to_be_visible()
    page.reload()
    expect(message(page)).to_have_value("Second")
    expect(page.locator('[data-to="codex"]')).to_have_attribute("aria-pressed", "true")
    assert agents.asked("codex") == 1


def test_a_new_chat_offers_only_panels_it_can_hold(chat_page, project, monkeypatch):
    monkeypatch.setattr("comitia.host._is_installed", lambda tool: True)
    panel = """participants:
  one: {tool: claude}
  two: {tool: codex}
lead: {human: true, authority: decide}
exchange: {type: panel, visibility: shared}
outputs:
  decision: {type: decision, source: lead, primary: true}
"""
    project.write("recipes/talk.yml", panel)
    project.write("recipes/risks.yml", panel + "  risks: {type: findings, source: participants}\n")
    written = panel.replace("decision, source: lead", "summary, source: synthesizer")
    written += "synthesizer: {human: true, inputs: [responses]}\n"
    project.write("recipes/written.yml", written)
    page, service, agents = chat_page
    agents.said["two"], agents.gates["two"] = Responses("Two says 1"), agents.gates["codex"]
    known = {item["name"]: item["error"] for item in service.recipes()["recipes"]}
    assert [known[name] for name in ("talk", "risks", "written")] == [None] * 3
    page.reload()
    page.get_by_text("Models, icons and more agents").click()
    options = page.get_by_label("Or use a panel saved in this project").locator("option")
    expect(options).to_have_text(["No, use the agents above", "talk"])
    page.get_by_label("Or use a panel saved in this project").select_option("talk")
    send(page, "@two Just you")
    expect(answer(page, "two")).to_contain_text("Two says 1")
    assert service.chat("1")["rounds"][0]["to"] == ["two"]


def test_a_removed_agent_is_not_remembered_as_the_one_to_ask(chat_page):
    page, _, _ = chat_page
    message(page).fill("@codex Just you")
    expect(page.locator('[data-to="codex"]')).to_have_attribute("aria-pressed", "true")
    for _ in range(2):
        page.locator('[data-agent="codex"]').click()
    expect(page.locator('[data-to="codex"]')).to_be_hidden()
    page.reload()
    expect(message(page)).to_have_value("Just you")
    expect(page.locator('[data-to="codex"]')).to_be_hidden()


def test_enter_keeps_its_other_meanings(chat_page):
    page, service, _ = chat_page
    field = message(page)
    field.fill("One")
    field.press("Shift+Enter")
    field.press_sequentially("two")
    expect(field).to_have_value("One\ntwo")
    field.evaluate(
        """node => node.dispatchEvent(new KeyboardEvent("keydown",
            {key:"Enter", isComposing:true, bubbles:true, cancelable:true}))"""
    )
    expect(field).to_have_value("One\ntwo")
    assert not service.runs()["runs"]


def test_a_new_chat_keeps_its_choices(chat_page, project):
    project.write("notes.md", "Quotas first")
    page, service, agents = chat_page
    message(page).fill("Read this")
    page.get_by_role("button", name="Attach").click()
    page.locator("[data-file='notes.md']").click()
    page.get_by_text("Models, icons and more agents").click()
    page.get_by_role("group", name="claude").get_by_label("Model").select_option("claude-large")
    page.get_by_role("group", name="claude").get_by_label("Effort").select_option("high")
    page.get_by_role("button", name="Add another Codex CLI").click()
    page.locator(".agent", has_text="codex").first.click()
    page.get_by_role("link", name="Runs", exact=True).click()
    page.get_by_role("link", name="New chat", exact=True).click()
    expect(message(page)).to_have_value("Read this")
    expect(page.locator(".chip")).to_contain_text("notes.md")
    agents.said["codex-2"] = Responses("Second opinion")
    agents.gates["codex-2"] = agents.gates["codex"]
    message(page).press("Enter")
    expect(answer(page, "codex-2")).to_contain_text("Second opinion")
    members = service.chat("1")["members"]
    assert [(m["id"], m["model"], m["effort"]) for m in members] == [
        ("claude", "claude-large", "high"),
        ("codex-2", None, None),
    ]
    assert "Quotas first" in agents.said["claude"].prompts[0]
    page.get_by_role("link", name="New chat", exact=True).click()
    expect(message(page)).to_have_value("")
    # The next chat starts with the agents of the last one.
    expect(page.locator(".agent[aria-pressed=true]")).to_have_count(2)


def test_strict_chat_asks_before_every_message(chat_page, project):
    page, service, agents = chat_page
    project.write(".comitia.yml", "approval: strict")
    send(page, "First")
    approve = page.get_by_text("Approve and run", exact=True)
    expect(approve).to_be_visible()
    assert not service.runs()["runs"]
    approve.click()
    expect(answer(page, "claude")).to_contain_text("Claude says 1")
    send(page, "Second")
    assert "claude and codex" in confirm(page, yes=False)
    expect(message(page)).to_have_value("Second")
    assert agents.asked("claude") == 1
    message(page).press("Enter")
    agents.gates["claude"].clear()
    confirm(page)
    expect(answer(page, "codex")).to_contain_text("Codex says 2")
    send(page, "Third")
    message(page).fill("Fourth")
    agents.gates["claude"].set()
    # Turning down the waiting message gives it back without touching newer words.
    confirm(page, yes=False)
    expect(message(page)).to_have_value("Third\n\nFourth")


def test_new_answers_are_counted_until_they_are_read(chat_page):
    page, _, agents = chat_page
    agents.gates["claude"].clear()
    send(page, "Take your time")
    expect(answer(page, "codex")).to_contain_text("Codex says 1")
    page.get_by_role("link", name="Runs", exact=True).click()
    count = page.locator("#waiting-count")
    expect(count).to_be_hidden()
    agents.gates["claude"].set()
    expect(count).to_have_text("1", timeout=15_000)
    page.locator("#recent-runs a").click()
    expect(answer(page, "claude")).to_contain_text("Claude says 1")
    expect(count).to_be_hidden()


def test_chat_about_a_run_and_from_the_run_form(chat_page, project):
    page, _, agents = chat_page
    run = finished_review(project)
    open_run(page, run)
    page.get_by_role("button", name="Chat about it").click()
    send(page, "Which one first?")
    expect(answer(page, "claude")).to_contain_text("Claude says 1")
    assert "issue 1" in agents.said["claude"].prompts[0]
    # A chat has no findings to talk about, and its run page leads back to it.
    page.goto(page.url.split("#")[0] + "#/run/2")
    page.get_by_role("link", name="Open chat").click()
    expect(answer(page, "claude")).to_be_visible()
    page.goto(page.url.split("#")[0] + "#/chat/1")
    expect(page).to_have_url(re.compile("#/run/1$"))


def test_chat_fits_a_phone(chat_page):
    page, _, agents = chat_page
    agents.said["claude"].answers[0] = "A long answer.\n\n" * 40
    phone = page.context.browser.new_context(
        viewport={"width": 360, "height": 640}, is_mobile=True, has_touch=True, color_scheme="dark"
    ).new_page()
    phone.goto(page.url)
    field = message(phone)
    field.fill("Hello")
    field.press("Enter")
    # Enter is the only way to start a new line on a phone.
    expect(field).to_have_value("Hello\n")
    agents.gates["codex"].clear()
    phone.get_by_role("button", name="Send").tap()
    expect(answer(phone, "claude")).to_contain_text("A long answer.")
    agents.gates["codex"].set()
    news = phone.get_by_role("button", name="New answer")
    expect(news).to_be_visible()
    news.tap()
    expect(answer(phone, "codex")).to_be_in_viewport()
    expect(news).to_be_hidden()
    assert phone.evaluate("document.documentElement.scrollWidth <= innerWidth")
    expect(message(phone)).to_be_in_viewport()
    phone.get_by_role("link", name="New chat", exact=True).tap()
    phone.get_by_role("link", name="Hello").tap()
    expect(answer(phone, "codex")).to_be_visible()


def test_chat_says_why_it_cannot_start(chat_page, monkeypatch):
    page, service, _ = chat_page
    service.can_approve = False
    page.reload()
    expect(page.locator("#stage")).to_contain_text("This page is read-only")
    service.can_approve = True
    monkeypatch.setattr(catalog, "tools", lambda *args, **kwargs: [])
    page.reload()
    expect(page.locator("#stage")).to_contain_text("No agent is installed")


def icon_button(scope):
    return scope.get_by_role("button", name=re.compile("^Icon: "))


def pick_icon(page, scope, name):
    icon_button(scope).click()
    page.get_by_role("dialog").get_by_role("button", name=name, exact=True).click()
    expect(icon_button(scope)).to_have_attribute("aria-label", "Icon: " + name)
    expect(icon_button(scope)).to_be_focused()


def test_everyone_in_the_bundled_recipes_has_a_picture(browser_page):
    page, _, _ = browser_page
    people = {}
    for name, text in recipe.builtins().items():
        spec = contract.parse(text)
        seats = {**spec.roles, **({"synthesizer": spec.synthesizer} if spec.synthesizer else {})}
        people[name] = {
            "lead": spec.lead_id,
            "seats": [{"id": who, "tool": seat.tool or "human"} for who, seat in seats.items()],
        }
    drawn = page.evaluate(
        """async (recipes) => {
            const {faces} = await import("/assets/faces.js");
            return Object.entries(recipes).map(([name, {lead, seats}]) => {
                const {face, tone} = faces(seats, lead);
                return [name, seats.map(({id}) => [id, face(id).textContent, tone(id),
                    face(id).querySelectorAll(":scope > svg").length])];
            });
        }""",
        people,
    )
    assert len(drawn) == len(recipe.builtins())
    for name, seats in drawn:
        for who, initials, _, pictures in seats:
            assert (initials, pictures) == ("", 1), (name, who)
        assert len({tone for _, _, tone, _ in seats}) == len(seats), name


def test_icons_tools_and_initials_look_different(browser_page):
    page, _, _ = browser_page
    tools = [tool["id"] for tool in catalog.tools(Path.cwd())]
    drawn = page.evaluate(
        """async ([tools, icons]) => {
            const {faces, shortName} = await import("/assets/faces.js");
            const two = ["reviewer", "reviewer-2"];
            const look = (one) => faces([one]).face(one.id);
            const html = (one) => look(one).outerHTML.replace(/sweep-\\d+/g, "sweep");
            return {
                tools: [...tools, "new-tool"].map(tool => html({id: shortName(tool), tool})),
                icons: icons.map(icon => html({id: "dana", icon})),
                picked: html({id: "security", icon: "architect"}) === html({id: "architect"}),
                unknown: html({id: "security", icon: "retired"}) === html({id: "security"}),
                badge: look({id: "architect", tool: "codex"}).querySelectorAll("i svg").length,
                second: look({id: "codex-2", tool: "codex"}).textContent,
                named: look({id: "dana", tool: "codex"}).textContent,
                odd: look({id: "constructor", tool: "codex"}).textContent,
                same: two.map(faces(two.map(id => ({id}))).tone),
            };
        }""",
        [tools, contract.ICONS],
    )
    assert len(tools) >= 7
    assert len(set(drawn["tools"])) == len(tools) + 1
    assert len(set(drawn["icons"])) == len(contract.ICONS)
    assert drawn["picked"] and drawn["unknown"] and drawn["badge"] == 1
    assert (drawn["second"], drawn["named"], drawn["odd"]) == ("2", "DA", "CO")
    assert len(set(drawn["same"])) == 2


def test_an_agent_in_a_chat_can_have_another_icon(chat_page):
    page, service, _ = chat_page
    page.get_by_text("Models, icons and more agents").click()
    row = page.get_by_role("group", name="claude", exact=True)
    picture = page.locator('.agent[data-agent="claude"] .avatar')
    before = picture.inner_html()
    icon_button(row).click()
    dialog = page.get_by_role("dialog", name="Icon for claude")
    expect(dialog.locator("[aria-pressed=true]")).to_have_text("Automatic")
    page.keyboard.press("Escape")
    expect(dialog).to_have_count(0)
    assert picture.inner_html() == before
    pick_icon(page, row, "Architect")
    # The picture is all that changed.
    expect(page.locator(".agent")).to_have_text(["claude", "codex"])
    assert picture.inner_html() != before
    send(page, "Which cache?")
    expect(answer(page, "claude")).to_contain_text("Claude says 1")
    expect(answer(page, "claude").locator("header")).to_contain_text("Claude Code")
    expect(answer(page, "claude").locator(".avatar > i svg")).to_have_count(1)
    assert [(m["id"], m["tool"], m["icon"]) for m in service.chat("1")["members"]] == [
        ("claude", "claude", "architect"),
        ("codex", "codex", None),
    ]
    # The next chat starts with the same picture, and it can go back.
    page.get_by_role("link", name="New chat", exact=True).click()
    page.get_by_text("Models, icons and more agents").click()
    expect(icon_button(row)).to_have_text("Architect")
    pick_icon(page, row, "Automatic")
    assert picture.inner_html() == before


def test_a_recipe_keeps_everything_but_the_icon(browser_page, project):
    page, _, _ = browser_page
    text = """participants:
  first:
    tool: claude
    instructions: Count the risks.
  second:
    human: true
exchange:
  type: independent
outputs:
  answers:
    type: responses
    source: participants
"""
    saved = project.write("recipes/ours.yml", text)
    page.goto(page.url.split("#")[0] + "#/recipe/ours")
    card = lambda name: page.locator(f'.card[data-role="{name}"]')  # noqa: E731
    expect(icon_button(card("first"))).to_have_attribute("aria-label", "Icon: Automatic")
    pick_icon(page, card("first"), "Skeptic")
    expect(card("first").locator("h3")).to_have_text("first")
    expect(card("first").get_by_label("Instructions")).to_have_value("Count the risks.")
    pick_icon(page, card("second"), "CTO")
    page.get_by_role("button", name="Save", exact=True).click()
    confirm(page)
    expect(page.get_by_text("Saved · ours", exact=True)).to_be_visible()
    wanted = text.replace("the risks.\n", "the risks.\n    icon: skeptic\n").replace(
        "human: true\n", "human: true\n    icon: cto\n"
    )
    assert contract.parse(saved.read_text()) == contract.parse(wanted)
    # A person who becomes an agent keeps the picture. Automatic takes the setting away.
    card("second").get_by_label("Occupant").select_option("claude")
    expect(icon_button(card("second"))).to_have_text("CTO")
    pick_icon(page, card("first"), "Automatic")
    page.get_by_role("tab", name="YAML").click()
    confirm(page)
    expect(page.get_by_label("Recipe YAML")).to_have_value(re.compile("icon: cto"))
    assert "skeptic" not in page.get_by_label("Recipe YAML").input_value()


def test_a_panel_keeps_its_icons_during_your_turn(browser_page, project):
    from test_routing import PANEL
    from test_runner import prepare

    from comitia import service

    page, _, _ = browser_page
    text = PANEL.replace("lead: {tool: claude", "lead: {human: true").replace(
        "a: {tool: claude}", "a: {tool: claude, icon: tester}"
    )
    run = prepare(project, text)
    assert runner.execute(run)["status"] == "waiting"
    page.goto(page.url.split("#")[0] + f"#/run/{run.id}")
    people = page.locator(".person", has=page.locator(".avatar"))
    expect(people).to_have_text(["a", "Bb"])
    expect(people.first.locator(".avatar > svg")).to_have_count(1)
    picture = people.first.locator(".avatar").inner_html()
    action = {"to": ["a"], "question": "Ready?"}
    request = web.Service(project.root, can_approve=True).run(str(run.id))["pending"]["id"]
    service.resume(run, lambda _: "user", role="lead", request_id=request, reply=json.dumps(action))
    assert runner.execute(run, ask=Responses("Yes"))["status"] == "waiting"
    page.reload()
    expect(page.locator("#stage article .prose", has_text="Yes")).to_be_visible()
    assert page.locator("#stage article .avatar").last.inner_html() == picture


def test_an_agent_named_after_its_tool_keeps_the_logo_during_your_turn(browser_page, project):
    from test_routing import PANEL
    from test_runner import prepare

    page, _, _ = browser_page
    text = PANEL.replace("lead: {tool: claude", "lead: {human: true").replace(
        "a: {tool: claude}", "claude: {tool: claude}"
    )
    run = prepare(project, text)
    assert runner.execute(run)["status"] == "waiting"
    page.goto(page.url.split("#")[0] + f"#/run/{run.id}")
    picture = page.locator(".person", has_text="claude").locator(".avatar")
    expect(picture).to_have_class("avatar tool")
    expect(picture.locator("svg")).to_have_count(1)


def test_an_installed_tool_can_stand_in_for_a_missing_one(browser_page, monkeypatch):
    monkeypatch.setattr("comitia.host._is_installed", lambda tool: tool.value == "claude")
    page, service, _ = browser_page

    def refuse(request, **kwargs):
        if request.backend.tool.value != "claude":
            raise ValueError("codex is not installed.")
        return fake_preflight(request, **kwargs)

    service._preflight = refuse
    page.goto(page.url.split("#")[0] + "#/new")
    page.reload()
    recipe = page.get_by_label("Recipe", exact=True)
    needy = recipe.locator('optgroup[label="Built-in, needs another tool"]')
    expect(needy).to_contain_text("brief")
    recipe.select_option("brief")
    expect(page.locator(".recipe-note")).to_contain_text("Not installed here: Codex CLI")
    page.get_by_label("Goal").fill("Ship?")
    page.get_by_role("button", name="Run now").click()
    expect(page.locator(".plan .error")).to_contain_text("This plan is refused")
    page.get_by_role("button", name="Use Claude Code instead").click()
    expect(page.get_by_text("editor uses Claude Code instead of Codex CLI.")).to_be_visible()
    expect(page.get_by_role("button", name="Approve and run")).to_be_enabled()
    expect(page.get_by_label("Use Claude Code instead of")).to_be_checked()

"""Optional Chrome regression. Run with Python, Playwright and Chrome installed."""

import json
import os
import threading
from pathlib import Path
from tempfile import TemporaryDirectory

from playwright.sync_api import expect, sync_playwright

from comitia import api, web


def exercise(root: Path) -> None:
    (root / ".git").mkdir()
    (root / "skills/check").mkdir(parents=True)
    (root / "skills/check/SKILL.md").write_text("Check.")
    (root / "personas/reader").mkdir(parents=True)
    (root / "personas/reader/instructions.md").write_text("Review.")
    (root / ".mcp.json").write_text(json.dumps({"mcpServers": {"metrics": {}}}))
    page = web.Service(root, can_approve=False)
    server = web.serve(page)
    worker = threading.Thread(target=server.serve_forever, daemon=True)
    worker.start()
    try:
        with sync_playwright() as driver:
            browser = driver.chromium.launch(channel="chrome")
            tab = browser.new_page()
            errors = []
            tab.on("pageerror", lambda exc: errors.append(str(exc)))
            tab.set_default_timeout(7000)
            tab.goto(server.url() + "#/recipe/+new")
            tab.get_by_label("Name", exact=True).wait_for(timeout=30_000)
            tab.get_by_label("Name", exact=True).fill("catalog-test")
            tab.get_by_role("combobox", name="Occupant", exact=True).select_option("codex")
            model = tab.get_by_role("combobox", name="Model", exact=True)
            occupant = tab.get_by_role("combobox", name="Occupant", exact=True)
            effort = tab.get_by_role("combobox", name="Effort", exact=True)
            occupant.select_option("grok")
            expect(effort).to_be_disabled()
            model.select_option("@custom")
            tab.get_by_label("Custom model ID", exact=True).fill("grok-4.7")
            expect(effort).to_be_enabled()
            effort.select_option("medium")
            model.select_option("")
            expect(effort).to_be_disabled()
            expect(effort).to_have_value("")
            occupant.select_option("codex")
            model.select_option("gpt-6.2-sol")
            tab.get_by_role("combobox", name="Effort", exact=True).select_option("xhigh")
            tab.get_by_role("combobox", name="Occupant", exact=True).select_option("claude")
            expect(model).to_have_value("")
            model.select_option("@custom")
            tab.get_by_label("Custom model ID", exact=True).fill("manual-id")
            tab.get_by_role("combobox", name="Effort", exact=True).select_option("high")
            persona = tab.get_by_label("Persona folder", exact=True)
            assert persona.evaluate("e=>Array.from(e.list.options, o=>o.value)") == [
                "personas/reader"
            ]
            persona.fill("personas/reader")
            expect(tab.get_by_label("Instructions", exact=True)).to_be_disabled()
            outputs = tab.get_by_role("combobox", name="Output type", exact=True)
            outputs.select_option("findings")
            for choice in ("skills/check", "metrics"):
                tab.get_by_label(choice, exact=True).check()
                expect(outputs).to_have_value("findings")
            custom = tab.get_by_label("Skills custom name", exact=True)
            custom.fill("skills/extra")
            custom.locator("..").get_by_role("button", name="Add").click()
            extra = tab.get_by_label("skills/extra", exact=True)
            expect(extra).to_be_checked()
            extra.uncheck()
            expect(outputs).to_have_value("findings")
            outputs.select_option("responses")
            tab.get_by_role("button", name="Save as mine").click()
            expect(tab.get_by_role("heading", name="catalog-test", exact=True)).to_be_visible()
            spec = api.load(root, "catalog-test")
            role = spec.roles["expert"]
            assert role.model == "manual-id" and role.effort == "high"
            assert role.persona == "personas/reader"
            assert role.skills == ("skills/check",) and role.mcp == ("metrics",)
            expect(tab.get_by_label("Custom model ID", exact=True)).to_have_value("manual-id")
            assert not errors
            browser.close()
    finally:
        server.shutdown()
        server.server_close()
        worker.join()


if __name__ == "__main__":
    with TemporaryDirectory() as directory:
        root = Path(directory).resolve()
        os.environ["COMITIA_HOME"] = str(root / "store")
        exercise(root)

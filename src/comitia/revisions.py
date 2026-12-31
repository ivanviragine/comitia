"""A prior ledger is an approved input. The author log is never evidence."""

from __future__ import annotations

from functools import partial
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal

from pydantic import BaseModel, ConfigDict, Field, StrictInt, TypeAdapter

from comitia import contract, diffs, plan, records, store, visibility
from comitia import findings as fd
from comitia.recipe import RECIPES_DIR

if TYPE_CHECKING:
    from comitia.runner import Runner


def _origins(root: Path, items: list[plan.MaterialItem]) -> list[dict[str, Any] | str]:
    # Compare host and repository separately using the approved plan, even
    # when the sidecar of an earlier capture is no longer available.
    origins = [diffs.source(root, m.path) or m.path for m in items]
    return [{"pr": o["pr"]} if isinstance(o, dict) and "pr" in o else o for o in origins]


class _ReviewIdentity(BaseModel):
    """Enough for candidate discovery, never sufficient to authorize reuse."""

    spec: contract.Recipe
    material: list[plan.MaterialItem]
    origin: str | None = None
    destination: dict[str, Any] | None = None
    pr_revisions: list[dict[str, Any]] = Field(default_factory=list)


def _review_roles(spec: contract.Recipe) -> dict[str, Any]:
    """Purpose, identity and authority stay stable across backend changes."""
    return {
        name: role.model_dump(exclude={"tool", "model", "effort", "capacity_candidates"})
        for name, role in spec.effective_roles.items()
    }


def _compatible(
    folder: store.RunFolder,
    old: plan.Plan | _ReviewIdentity,
    spec: contract.Recipe,
    wanted: list[dict[str, Any] | str] | None,
    revisions: list[dict[str, Any]],
    origin: str | None = None,
) -> bool:
    # Heads change between revisions. A PR number is scoped to its base repository.
    previous = [old.destination] if old.destination else old.pr_revisions
    if [(rev.get("repo"), rev.get("pr")) for rev in previous] != [
        (rev["repo"], rev["pr"]) for rev in revisions
    ]:
        return False
    return bool(
        (wanted is None or wanted)
        and old.spec
        and "findings" in old.spec.kinds
        and "findings" in spec.kinds
        and old.spec.lead_id == spec.lead_id
        and (old.spec.lead and old.spec.lead.authority) == (spec.lead and spec.lead.authority)
        and _review_roles(old.spec) == _review_roles(spec)
        and old.spec.exchange == spec.exchange
        and old.origin == origin
        and (origin is not None or wanted is None or _origins(folder.root, old.material) == wanted)
        # An existing child pins a verified generation. Its parent may
        # currently be recovering an unrelated call.
        and (wanted is None or folder.read_state().get("status") in {"partial", "done"})
    )


def resolve_prior(
    root: Path,
    reference: str | int,
    name: str,
    spec: contract.Recipe,
    items: list[plan.MaterialItem],
    revisions: list[dict[str, Any]],
    *,
    recipe_file: str | None = None,
    origin: str | None = None,
    captured: dict[str, Any] | None = None,
    captured_only: bool = False,
) -> tuple[store.RunFolder, plan.Plan, dict[str, Any]]:
    """Only bind a verified review. Never silently replace damaged evidence."""

    def verified(folder: store.RunFolder) -> tuple[store.RunFolder, plan.Plan, dict[str, Any]]:
        parent, evidence = load_prior_evidence(
            folder,
            spec,
            items,
            revisions,
            origin=origin,
            captured=captured,
            captured_only=captured_only,
        )
        return folder, parent, evidence

    if not isinstance(reference, str) or reference.strip().lower() not in {"last", "latest"}:
        return verified(store.find_run(root, reference))
    ids = store.run_ids(root)
    if not ids:
        raise plan.PlanError("This project has no runs yet.")
    wanted = _origins(root, items)
    recent: list[str] = []
    rejected: int | None = None
    for run_id in reversed(ids):
        folder = store.RunFolder(root, run_id)
        if not folder.exists():
            continue
        try:
            if folder.read_state().get("status") not in {"partial", "done"}:
                continue
            data = store.read_json(folder.plan)
            if (
                not isinstance(data, dict)
                or data.get("version") != plan.PLAN_VERSION
                or not isinstance(data.get("recipe"), str)
            ):
                continue
            # Never infer a saved source from today's project files.
            previous = data["recipe"], data.get("recipe_file")
            # Older explicit .YML paths were stored verbatim. Match only the
            # recorded project path, without resolving on-disk aliases.
            if (
                recipe_file
                and previous[1] is None
                and root / previous[0] == root / RECIPES_DIR / recipe_file
            ):
                previous = name, recipe_file
            # The browser keeps on-disk spelling. The CLI can resolve the
            # same Windows file via a differently cased name or extension.
            if previous != (name, recipe_file) and not (
                recipe_file
                and isinstance(previous[1], str)
                and Path(previous[1]) == Path(recipe_file)
                and Path(previous[0]) == Path(name)
            ):
                continue
            old = _ReviewIdentity.model_validate(data, context="saved_plan")
        except (store.StoreError, ValueError):
            # Without an identity we cannot establish a match. A recognizable
            # review still has to pass full plan and evidence validation below.
            continue
        if not old.spec or "findings" not in old.spec.kinds:
            continue
        if _compatible(folder, old, spec, wanted, revisions, origin):
            try:
                candidate = verified(folder)
            except (plan.PlanError, store.StoreError, fd.FindingError, OSError, ValueError):
                if rejected is None:
                    rejected = run_id
                continue
            if rejected is not None:
                raise plan.PlanError(
                    f"Cannot verify review {rejected}. Check saved files and permissions. "
                    "To check against the older verified "
                    f"review {run_id}, explicitly select --prior {run_id}."
                )
            return candidate
        if len(recent) < 5:
            origins = _origins(root, old.material)
            if old.destination or old.pr_revisions:
                origins = [
                    f"{r.get('repo')}#{r.get('pr')}"
                    for r in ([old.destination] if old.destination else old.pr_revisions)
                ]
            recent.append(f"{run_id} ({', '.join(map(str, origins))})")
    if rejected is not None:
        raise plan.PlanError(
            f"Cannot verify review {rejected}. Check saved files and permissions. "
            "No older verified match was found."
        )
    hint = f" Recent runs of {name}: {', '.join(recent)}." if recent else ""
    raise plan.PlanError(
        f"No compatible earlier review of {wanted} by {name}. "
        f"Check the material, roles and exchange or use --prior <number>.{hint}"
    )


def load_prior_evidence(
    folder: store.RunFolder,
    spec: contract.Recipe,
    items: list[plan.MaterialItem],
    revisions: list[dict[str, Any]],
    *,
    captured: dict[str, Any] | None = None,
    origin: str | None = None,
    captured_only: bool = False,
) -> tuple[plan.Plan, dict[str, Any]]:
    root, prior = folder.root, folder.id
    old, inputs = records.verify(folder)
    if revisions and not (old.destination or old.pr_revisions):
        raise plan.PlanError("Earlier review lacks PR repository identities. Start a fresh review.")
    # A verified recheck already pinned both runs and the parent's
    # seal. Do not try to rediscover their identities from mutable diff sidecars.
    wanted = None if captured_only and captured is not None else _origins(root, items)
    if not _compatible(folder, old, spec, wanted, revisions, origin):
        raise plan.PlanError("Incompatible prior run for these findings")
    sealed = records.Ledger(folder).snapshot(captured["digest"] if captured else None)
    if sealed.get("run") != folder.id or sealed.get("plan") != old.plan_id:
        raise plan.PlanError("Prior exchange does not match its review")
    # Recheck sealed evidence and origins, freezing only the approved author overlay.
    outcome = (
        fd.Outcome.model_validate(captured["outcome"]) if captured is not None else fd.load(folder)
    )
    if not outcome.matches_exchange(prior, sealed["records"]):
        raise plan.PlanError("Prior findings do not match the sealed participant claims")
    material = next(
        ({"draft": r["value"]} for r in reversed(sealed["records"]) if r["kind"] == "artifact"),
        inputs.material,
    )
    origins = dict((inputs.prior_evidence or {}).get("origins", {}))
    for f in outcome.findings:
        if (f.refreshed_in or f.first_run) == prior:
            origins[f.id] = (
                _cited_draft(f, sealed["records"], material, prior)
                if old.format == "critique"
                else material
            )
        elif f.id not in origins:
            origins[f.id] = records.verify(store.find_run(root, f.refreshed_in or f.first_run))[
                1
            ].material
    return old, {
        "origins": origins,
        # Preserve prompts already approved before integration names were bound.
        **(
            {
                "original_names": {
                    fid: next(iter(evidence)).removeprefix("1-")
                    for fid, evidence in origins.items()
                    if "draft" not in evidence
                }
            }
            if origin and (captured is None or "original_names" in captured)
            else {}
        ),
        "material": inputs.material,
        "digest": records.digest(sealed),
        # Older verdicts made an omitted match list indistinguishable from [].
        # Bind both ordering and validation so stopped rechecks need a fresh plan.
        **(
            {"claims_before_history": True, "explicit_matches": True}
            if spec.exchange.type == "independent"
            else {}
        ),
        "outcome": outcome.model_dump(mode="json"),
        "accepted_draft": material.get("draft") if old.format == "critique" else None,
    }


def _cited_draft(
    finding: fd.Finding, rows: list[dict[str, Any]], fallback: dict[str, str], run_id: int
) -> dict[str, str]:
    """Resolve a critic's turn to the draft it reviewed, or a reviser's own artifact."""
    cited = {ref.turn for ref in finding.turns if ref.run == run_id}
    versions = {
        row["value"]["version"]
        for row in rows
        if row["id"] in cited
        and row["kind"] == "shared_turns"
        and isinstance(row["value"], dict)
        and "critique" in row["value"]
    }
    # Multiple cited turns may span revisions. Prefer the most recent cited
    # draft containing the quoted passage, then the most recent cited draft.
    drafts = [
        row["value"]
        for row in reversed(rows)
        if row["kind"] == "artifact" and row["id"] in (cited | versions)
    ]
    if not drafts:
        return fallback
    # Distinct matched claims can cite different versions of the same draft.
    # Keep the newest cited source of each quote for the next deletion check.
    cited_drafts = {}
    for quote in finding.quotes:
        for index, draft in enumerate(drafts):
            if fd.normalise(quote) in fd.normalise(draft):
                cited_drafts[index] = draft
                break
    if not cited_drafts:
        return {"draft": drafts[0]}
    return {
        ("draft" if i == 0 else f"draft-{i + 1}"): cited_drafts[key]
        for i, key in enumerate(sorted(cited_drafts))
    }


class Vote(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    verdict: Literal["fixed", "open"]
    reason: str
    kind: Literal["quote", "deletion"] = "quote"
    text: str = ""
    file: str | None = None
    matches: list[StrictInt] = Field(default_factory=list)


class MatchingVote(Vote):
    """With fresh claims, distinguish an explicit empty match list from an omitted answer."""

    matches: list[StrictInt]


def recheck(
    work: Runner, fresh: dict[str, list[dict[str, Any]]] | None = None
) -> tuple[fd.Outcome, dict[tuple[str, int], str]]:
    """Return judgments and the validated (reviewer, fresh number) links separately."""
    links: dict[tuple[str, int], str] = {}
    before = work.inputs.prior_evidence
    if not before:
        return fd.Outcome(run=work.run.id), links
    outcome = fd.Outcome.model_validate(before["outcome"])
    outcome.prior = outcome.run
    outcome.run = work.run.id
    current = next(
        (r["value"] for r in reversed(work.rows) if r["kind"] == "artifact"),
        None,
    )
    votes: dict[str, list[fd.Evidence]] = {}
    disputed: set[str] = set()
    for f in outcome.findings:
        f.new = False
    tasks = {}
    targets = {}
    for who in work.spec.roles:
        if fresh is not None and who not in fresh:
            # A missing first view cannot clear an earlier blocker.
            disputed.update(
                f.id
                for f in outcome.findings
                if work.plan.visibility == "shared" or who in f.raised_by
            )
            continue
        claims = (fresh or {}).get(who, [])
        earlier = {
            f.id: f
            for f in outcome.findings
            if f.needs_judgment(who, shared=work.plan.visibility == "shared", fresh=bool(claims))
        }
        if not earlier:
            continue

        def parse(
            text: str,
            wanted: frozenset[str] = frozenset(earlier),
            own: frozenset[str] = frozenset(
                fid for fid, f in earlier.items() if who in f.raised_by
            ),
            count: int = len(claims),
        ) -> dict[str, Any]:
            answers = (
                TypeAdapter(dict[str, MatchingVote]).validate_json(text)
                if count
                else TypeAdapter(dict[str, Vote]).validate_json(text)
            )
            if answers.keys() != wanted or any(not v.reason for v in answers.values()):
                raise ValueError("Judge every listed finding with reasons")
            linked: set[int] = set()
            for fid, vote in answers.items():
                for index in vote.matches:
                    if fid not in own or not 1 <= index <= count or index in linked:
                        raise ValueError(
                            "Match each fresh claim to at most one of your own findings"
                        )
                    linked.add(index)
            return {k: v.model_dump() for k, v in answers.items()}

        key = "judge-" + who
        originals: dict[str, Any] = {}
        references = {}
        keys: dict[str, str] = {}
        for fid in earlier:
            origin = before["origins"][fid]
            digest = records.digest(origin)
            if digest not in keys:
                label = f"original-{len(keys) + 1}"
                keys[digest] = label
                if "draft" in origin:
                    originals[label] = origin
                elif fid in before.get("original_names", {}):
                    originals[label] = [
                        {"name": before["original_names"][fid], "text": next(iter(origin.values()))}
                    ]
                else:
                    originals[label] = work.plan.material_evidence(origin)
            references[fid] = keys[digest]
        context = [
            *visibility.project(work.rows, who),
            *([{"id": "claims-" + who, "fresh": dict(enumerate(claims, 1))}] if claims else []),
            {
                **(
                    {"accepted_draft": before["accepted_draft"]}
                    if before.get("accepted_draft")
                    else {}
                ),
                "id": "prior",
                "originals": originals,
                "original_by_finding": references,
                "findings": [f.model_dump(mode="json") for f in earlier.values()],
            },
        ]
        targets[who] = earlier
        # Older human requests must still match the exact prompt already shown.
        optional = ", file: optional source name"
        pending = work.data.get("pending") or {}
        saved = work.data["calls"].get(key, {})
        if pending.get("key") == key:
            if optional not in pending["prompt"].partition(visibility.EVIDENCE_HEADER)[0]:
                optional = ""
        elif saved.get("prompt_sha") and not saved.get("evidence_sha"):
            optional = ""
        tasks[who] = partial(
            work.call,
            who,
            key,
            "recheck",
            "Compare with the prior revision. Use original_by_finding to locate each finding's "
            "source in originals. Return JSON keyed by finding ID "
            "with {verdict: fixed or open, reason, kind: quote or deletion, "
            f"text: exact relevant evidence{optional}}}."
            + (
                " In each verdict add matches, a list of the 1-based numbers in fresh that "
                "repeat this issue even if reworded. Only link your own findings. Use [] "
                "for no matches. Match each claim at most once. For closed findings only "
                "the matches are used. A repeated dismissal stays dismissed."
                if claims
                else ""
            ),
            context,
            parse,
            schema={
                "type": "object",
                "properties": {
                    fid: (MatchingVote if claims else Vote).model_json_schema() for fid in earlier
                },
                "required": list(earlier),
                "additionalProperties": False,
            },
        )
    validated: set[str] = set()
    unmatched: set[str] = set()
    for who, answers in work.batch(tasks):
        key = "judge-" + who
        earlier = targets[who]
        if answers is None:
            disputed.update(earlier)
            unmatched.update(earlier)
            continue
        for fid, item in answers.items():
            vote = Vote.model_validate(item)
            turn = fd.TurnRef(run=work.run.id, turn=key, participant=who)
            target = earlier[fid]
            if who in target.raised_by and fresh and fresh.get(who):
                validated.add(fid)
            for index in vote.matches:
                links[who, index] = fid
            if target.status != "open":
                continue
            target.turns.append(turn)
            origins = before["origins"][fid]
            if current is not None:
                comparisons = [(name, current, old) for name, old in origins.items()]
            else:
                comparisons = [
                    (item.evidence_name, work.inputs.material[item.copy_name], old)
                    for item, old in zip(work.plan.material, origins.values(), strict=True)
                ]
            why: str | None = "unknown source"
            for name, new, old in comparisons:
                valid, why = fd.check_evidence(
                    vote.kind, vote.text, current=new, prior=old,
                    file=None if vote.file == name else vote.file,
                )
                if valid:
                    break
            if vote.verdict == "fixed" and why is None:
                votes.setdefault(fid, []).append(
                    fd.Evidence(
                        kind=vote.kind,
                        text=vote.text,
                        turn=turn,
                        run=work.run.id,
                        file=vote.file or name,
                    )
                )
            else:
                disputed.add(fid)
                reason = vote.reason if vote.verdict == "open" else f"{vote.reason} ({why})"
                target.objections.append(
                    fd.Objection(run=work.run.id, participant=who, text=reason, turn=turn)
                )
    for f in outcome.findings:
        # Preserve the approved prompt and retain the warning when the new
        # matching pass also failed. A status vote alone cannot resolve a duplicate.
        if f.id in validated and f.id not in unmatched:
            for remark in f.remarks:
                f.history.append(fd.HistoryEntry(run=f.first_run, status="open", note=remark))
            f.remarks.clear()
        if f.id in votes and f.id not in disputed:
            f.evidence = votes[f.id][0]
            f.status = "resolved"
        f.history.append(fd.HistoryEntry(run=work.run.id, status=f.status, note="recheck"))
    return outcome, links

"""
HTTP API for the desktop app.

The server is a thin layer. It does not reimplement any science: every
endpoint either starts a pipeline subprocess (see :mod:`vinakit.app.jobs`)
or reads what a finished run wrote to disk. That is deliberate -- the run
directory, not the app's memory, is the record, so closing the window loses
nothing and a run can be opened again later or inspected outside the app.

File access is confined to the workspace. Every path that arrives from the
client is resolved and checked to be inside it before anything is opened,
because the viewer legitimately needs to fetch arbitrary structure files
from a run directory and that is exactly the shape of a path-traversal bug.
"""

from __future__ import annotations

import csv
import json
import os
import re
import shutil
import tempfile
from pathlib import Path
from typing import Any, Optional

from ..logging_setup import get_logger

log = get_logger("app.server")

#: What the launch-time check did, if anything, so the first page load can
#: say so. A dict rather than a flag because the panel shows the steps.
_launch_update: dict = {}


def update_preferences() -> dict:
    """When updates are looked for, and whether they install themselves."""
    from . import settings as settings_mod

    stored = settings_mod.load()
    check = stored.get("update_check_on_launch")
    auto = stored.get("update_auto_install")
    return {
        # Looking is the default: an install that silently rots is worse
        # than one that mentions a new version on the Environment page.
        "check_on_launch": True if check is None else bool(check),
        # Installing is not. Code changing under someone mid-study, without
        # them asking, is not a thing to do by default.
        "auto_install": bool(auto),
    }


def check_for_updates_at_launch() -> dict:
    """Look for an update once, and install it if that was asked for.

    Runs on a background thread so a slow or unreachable remote cannot hold
    up the window opening. Every failure is swallowed into the result: not
    being able to reach GitHub is not a reason for the app not to start.
    """
    from .. import update as update_mod

    preferences = update_preferences()
    if not preferences["check_on_launch"]:
        return {}
    try:
        state = update_mod.status(fetch=True)
    except Exception as error:  # pragma: no cover - defensive
        log.warning("the update check failed: %s", error)
        return {}

    if state.error or state.behind == 0:
        return {"checked": True, "behind": state.behind, "error": state.error}

    log.info("%d new commits on origin/%s", state.behind, state.branch)
    if not preferences["auto_install"]:
        return {"checked": True, "behind": state.behind, "installed": False}

    if not state.updatable:
        log.info("not installing automatically: %s", state.blocked_because)
        return {
            "checked": True,
            "behind": state.behind,
            "installed": False,
            "error": state.blocked_because,
        }

    result = update_mod.apply()
    log.info("installed an update automatically: ok=%s", result["ok"])
    return {
        "checked": True,
        "behind": state.behind,
        "installed": result["ok"],
        "steps": result["steps"],
        "restart_required": result["restart_required"],
        "rerun_installer": result["rerun_installer"],
        "error": result["error"],
    }


def _start_launch_check() -> None:
    """Fire the launch-time check on a thread, once per process."""
    import threading

    def run() -> None:
        global _launch_update
        _launch_update = check_for_updates_at_launch()

    threading.Thread(target=run, name="vinakit-update-check", daemon=True).start()


try:  # pragma: no cover - exercised by the absence of the dependency
    # `from __future__ import annotations` turns every annotation into a
    # string, and FastAPI resolves those against this module's globals — not
    # against the locals of create_app(), where the rest of FastAPI is
    # imported. UploadFile is the one FastAPI type used *as an annotation*,
    # so it has to be a module global or /api/upload fails at request time
    # with "TypeAdapter[...UploadFile...] is not fully defined".
    from fastapi import UploadFile
except ImportError:
    UploadFile = Any  # create_app() raises SystemExit before this is used


def _require_fastapi():
    try:
        import fastapi  # noqa: F401
    except ImportError as exc:  # pragma: no cover
        raise SystemExit(
            "The vinakit app needs FastAPI and Uvicorn:\n"
            "    python -m pip install 'fastapi' 'uvicorn[standard]' python-multipart\n"
        ) from exc


def create_app(workspace: Optional[Path] = None):
    """Build the FastAPI application."""
    _require_fastapi()

    from fastapi import Body, FastAPI, File, HTTPException, Query
    from fastapi.middleware.cors import CORSMiddleware
    from fastapi.responses import (
        FileResponse,
        HTMLResponse,
        JSONResponse,
        PlainTextResponse,
        Response,
        StreamingResponse,
    )
    from fastapi.staticfiles import StaticFiles

    from .. import admet as admet_mod
    from .. import convert as convert_mod
    from .. import defaults
    from .. import depict as depict_mod
    from .. import figures as figures_mod
    from .. import pdbio
    from .. import poses as poses_mod
    from .. import variants as variants_mod
    from ..pdbio import load_structure
    from . import desktop
    from . import settings
    from .jobs import JobManager

    root = Path(workspace or default_workspace()).expanduser().resolve()
    root.mkdir(parents=True, exist_ok=True)
    manager = JobManager(root)

    app = FastAPI(title="vinakit", version=_version(), docs_url="/api/docs")
    app.add_middleware(
        CORSMiddleware,
        # The UI is served from this same process in the packaged app; in
        # development Vite serves it from another port.
        allow_origins=[
            "http://localhost:5173",
            "http://127.0.0.1:5173",
        ],
        allow_methods=["*"],
        allow_headers=["*"],
    )

    app.state.workspace = root
    app.state.jobs = manager

    # -- helpers -----------------------------------------------------------

    def current_root() -> Path:
        """The results folder in force right now.

        Read from app state on every call rather than captured once: the
        user can move the results folder while the app is running, and a
        path checked against the old root would then be refused.
        """
        return Path(app.state.workspace)

    def safe_path(raw: str) -> Path:
        """Resolve a client-supplied path, refusing anything outside root.

        ``resolve()`` follows symlinks, so a link planted inside the
        workspace cannot be used to read elsewhere either.
        """
        root = current_root()
        candidate = Path(raw).expanduser()
        if not candidate.is_absolute():
            candidate = root / candidate
        resolved = candidate.resolve()
        if resolved != root and root not in resolved.parents:
            raise HTTPException(
                status_code=403,
                detail="path is outside the workspace",
            )
        return resolved

    def run_dir(run_id: str) -> Path:
        path = safe_path(
            run_id if os.path.isabs(run_id) else str(current_root() / run_id)
        )
        if not path.is_dir():
            raise HTTPException(status_code=404, detail=f"no run directory {run_id}")
        return path

    # -- metadata ----------------------------------------------------------

    @app.get("/api/health")
    def health() -> dict[str, Any]:
        return {
            "ok": True,
            "version": _version(),
            "workspace": str(current_root()),
            # The UI needs this to decide how to hand a file over. In a
            # native window an <a download> navigates instead of saving,
            # which strands the user; there it must ask the server for a
            # save dialog instead.
            "desktop": desktop.available(),
        }

    @app.get("/api/workspace")
    def get_workspace() -> dict[str, Any]:
        """Where results are being written, and whether that can be changed."""
        current = current_root()
        usable = os.access(current, os.W_OK)
        return {
            "path": str(current),
            "writable": usable,
            "is_default": str(current) == str(Path.home() / "vinakit-runs"),
            "can_browse": desktop.available(),
            "pinned_by_env": bool(os.environ.get("VINAKIT_WORKSPACE")),
            "n_runs": sum(
                1
                for entry in current.iterdir()
                if entry.is_dir() and not entry.name.startswith(".")
            )
            if current.is_dir()
            else 0,
        }

    @app.post("/api/workspace")
    def set_workspace(payload: dict[str, Any] = Body(...)) -> dict[str, Any]:
        """Move the results folder.

        Existing runs are left where they are: moving gigabytes of output
        behind a single click is not something to do on the user's behalf.
        The previous folder can be chosen again to get back to them, and the
        answer says how many runs the new folder already holds.
        """
        if os.environ.get("VINAKIT_WORKSPACE"):
            raise HTTPException(
                status_code=409,
                detail=(
                    "the results folder is pinned by the VINAKIT_WORKSPACE "
                    "environment variable; unset it to choose one here"
                ),
            )

        if payload.get("browse"):
            picked = desktop.pick_folder(str(current_root()))
            if picked is None:
                return {"cancelled": True, "path": str(current_root())}
            target = picked
        else:
            raw = str(payload.get("path") or "").strip()
            if not raw:
                raise HTTPException(status_code=400, detail="give a path to use")
            target = Path(raw).expanduser()

        try:
            target = target.resolve()
            target.mkdir(parents=True, exist_ok=True)
        except OSError as error:
            raise HTTPException(
                status_code=400, detail=f"cannot use that folder: {error}"
            ) from error

        if not os.access(target, os.W_OK):
            raise HTTPException(
                status_code=400,
                detail=f"{target} is not writable",
            )

        app.state.workspace = target
        manager.workspace = target
        stored = settings.save({"workspace": str(target)})
        return {
            "cancelled": False,
            "path": str(target),
            "remembered": stored,
            "n_runs": sum(
                1
                for entry in target.iterdir()
                if entry.is_dir() and not entry.name.startswith(".")
            ),
        }

    @app.post("/api/save")
    def save_file(payload: dict[str, Any] = Body(...)) -> dict[str, Any]:
        """Write an export to disk.

        Takes either ``path`` (a file already in the workspace) or
        ``content`` (text or base64 the page generated).

        By default it writes straight into the results folder's ``exports``
        directory and says where it went. It used to always raise a native
        save dialog instead, which is modal: the request did not return
        until someone answered it, and nothing on the page said a dialog was
        waiting, so an export looked like a button that did nothing. The
        dialog is now opt-in through ``ask``, for when the user really does
        want to put the file somewhere else.
        """
        suggested = str(payload.get("name") or "vinakit-export")
        wants_dialog = bool(payload.get("ask")) and desktop.available()

        if not wants_dialog:
            target = current_root() / "exports" / Path(suggested).name
            try:
                target.parent.mkdir(parents=True, exist_ok=True)
                if payload.get("path"):
                    source = safe_path(str(payload["path"]))
                    if not source.is_file():
                        raise HTTPException(
                            status_code=404, detail=f"no such file: {source}"
                        )
                    shutil.copyfile(source, target)
                elif payload.get("content") is not None:
                    raw = str(payload["content"])
                    if payload.get("base64"):
                        import base64

                        try:
                            data = base64.b64decode(raw, validate=True)
                        except Exception as error:
                            raise HTTPException(
                                status_code=400,
                                detail=f"content is not valid base64: {error}",
                            ) from error
                    else:
                        data = raw.encode("utf-8")
                    target.write_bytes(data)
                else:
                    raise HTTPException(
                        status_code=400, detail="give a path or content"
                    )
            except OSError as error:
                raise HTTPException(
                    status_code=500, detail=f"could not write {target}: {error}"
                ) from error
            return {
                "supported": True,
                "saved": str(target),
                "cancelled": False,
                "can_reveal": desktop.available(),
            }

        if payload.get("path"):
            source = safe_path(str(payload["path"]))
            if not source.is_file():
                raise HTTPException(status_code=404, detail=f"no such file: {source}")
            target = desktop.save_copy(source, suggested)
        elif payload.get("content") is not None:
            raw = str(payload["content"])
            if payload.get("base64"):
                import base64

                try:
                    data = base64.b64decode(raw, validate=True)
                except Exception as error:
                    raise HTTPException(
                        status_code=400, detail=f"content is not valid base64: {error}"
                    ) from error
            else:
                data = raw.encode("utf-8")
            target = desktop.save_bytes(data, suggested)
        else:
            raise HTTPException(status_code=400, detail="give a path or content")

        return {
            "supported": True,
            "saved": str(target) if target else None,
            "cancelled": target is None,
            "can_reveal": True,
        }

    @app.post("/api/reveal")
    def reveal_file(payload: dict[str, Any] = Body(...)) -> dict[str, Any]:
        """Show a file in Finder/Explorer."""
        target = safe_path(str(payload.get("path") or ""))
        return {"ok": desktop.reveal(target)}

    @app.get("/api/doctor")
    def doctor() -> dict[str, Any]:
        """Backend availability, as the CLI's ``doctor`` reports it."""
        from .. import deps

        entries: list[dict[str, Any]] = []
        for dependency, available, detail in deps.report():
            entries.append(
                {
                    "key": dependency.key,
                    "name": dependency.name,
                    "required": dependency.required,
                    "available": available,
                    "detail": detail,
                    "purpose": dependency.purpose,
                    "install": dependency.install,
                    "note": dependency.note,
                }
            )
        missing = [e for e in entries if e["required"] and not e["available"]]
        return {
            "dependencies": entries,
            "ready": not missing,
            "missing_required": [e["name"] for e in missing],
        }

    # -- updates -----------------------------------------------------------

    @app.get("/api/update")
    def update_status(fetch: bool = Query(True)) -> dict[str, Any]:
        """Whether a newer version is available, and the preferences.

        ``fetch`` false answers from the last fetch without touching the
        network, which is what a page that is merely being redrawn wants.
        """
        from .. import update as update_mod

        state = update_mod.status(fetch=fetch)
        return {
            "status": state.as_dict(),
            "settings": update_preferences(),
            "applied_at_launch": _launch_update.copy(),
        }

    @app.post("/api/update")
    def update_apply() -> dict[str, Any]:
        """Fast-forward this installation."""
        from .. import update as update_mod

        result = update_mod.apply()
        log.info(
            "update requested: ok=%s restart=%s", result["ok"], result["restart_required"]
        )
        return result

    @app.post("/api/update/settings")
    def update_settings(payload: dict[str, Any] = Body(...)) -> dict[str, Any]:
        """Change when updates are looked for, and whether they install."""
        values: dict[str, Any] = {}
        if "check_on_launch" in payload:
            values["update_check_on_launch"] = bool(payload["check_on_launch"])
        if "auto_install" in payload:
            values["update_auto_install"] = bool(payload["auto_install"])
        if not values:
            raise HTTPException(
                status_code=400,
                detail="give check_on_launch, auto_install, or both",
            )
        # The two settings only make sense together, and either one can be
        # sent on its own, so the pair is kept coherent here rather than
        # relying on the interface to prevent the nonsensical combination.
        # Installing without looking cannot happen, and leaving "install
        # automatically" switched on while nothing ever looks would be a
        # setting that silently does nothing.
        if values.get("update_auto_install"):
            values["update_check_on_launch"] = True
        if values.get("update_check_on_launch") is False:
            values["update_auto_install"] = False
        settings.save(values)
        return {"settings": update_preferences()}

    # -- jobs --------------------------------------------------------------

    @app.get("/api/jobs")
    def list_jobs() -> dict[str, Any]:
        return {"jobs": [j.as_dict() for j in manager.list()]}

    @app.get("/api/jobs/{job_id}")
    def get_job(job_id: str, log_: bool = Query(False, alias="log")) -> dict[str, Any]:
        job = manager.get(job_id)
        if job is None:
            raise HTTPException(status_code=404, detail="no such job")
        return job.as_dict(include_log=log_)

    @app.post("/api/jobs/{job_id}/cancel")
    def cancel_job(job_id: str) -> dict[str, Any]:
        if not manager.cancel(job_id):
            raise HTTPException(status_code=409, detail="job is not running")
        return {"ok": True}

    @app.get("/api/jobs/{job_id}/stream")
    def stream_job(job_id: str):
        """Server-sent events: one message per change, ending with the result."""
        if manager.get(job_id) is None:
            raise HTTPException(status_code=404, detail="no such job")

        def generate():
            for snapshot in manager.watch(job_id):
                yield f"data: {json.dumps(snapshot)}\n\n"

        return StreamingResponse(
            generate(),
            media_type="text/event-stream",
            headers={
                "Cache-Control": "no-cache",
                "X-Accel-Buffering": "no",
            },
        )

    # -- starting work -----------------------------------------------------

    @app.post("/api/runs/screen")
    def start_screen(payload: dict[str, Any] = Body(...)) -> dict[str, Any]:
        """Run the whole pipeline."""
        args, label, outdir = _screen_args(payload, current_root())
        job = manager.submit(args, kind="screen", label=label, outdir=outdir)
        return job.as_dict()

    @app.post("/api/runs/prep-receptor")
    def start_prep_receptor(payload: dict[str, Any] = Body(...)) -> dict[str, Any]:
        source = _structure_source(payload, current_root())
        outdir = _new_run_dir(current_root(), payload.get("name") or "receptor")
        args = ["prep-receptor", source, "-o", str(outdir), "--non-interactive"]
        args += _common_receptor_args(payload)
        job = manager.submit(args, kind="prep-receptor", label=source, outdir=outdir)
        return job.as_dict()

    @app.post("/api/runs/prep-ligands")
    def start_prep_ligands(payload: dict[str, Any] = Body(...)) -> dict[str, Any]:
        ligands = _materialise_ligands(payload, current_root())
        outdir = _new_run_dir(current_root(), payload.get("name") or "ligands")
        args = ["prep-ligands", str(ligands), "-o", str(outdir), "--non-interactive"]
        if payload.get("ph") is not None:
            args += ["--ph", str(payload["ph"])]
        job = manager.submit(
            args, kind="prep-ligands", label=ligands.name, outdir=outdir
        )
        return job.as_dict()

    @app.post("/api/runs/box")
    def start_box(payload: dict[str, Any] = Body(...)) -> dict[str, Any]:
        source = _structure_source(payload, current_root())
        outdir = _new_run_dir(current_root(), payload.get("name") or "box")
        args = ["box", source, "-o", str(outdir), "--non-interactive"]
        if payload.get("site_ligand"):
            args += ["--site-ligand", str(payload["site_ligand"])]
        if payload.get("site_residues"):
            args += ["--site-residues", ",".join(payload["site_residues"])]
        if payload.get("blind"):
            args.append("--blind")
        job = manager.submit(args, kind="box", label=source, outdir=outdir)
        return job.as_dict()

    # -- fetching a structure ---------------------------------------------

    @app.post("/api/pubchem/resolve")
    def pubchem_resolve(payload: dict[str, Any] = Body(...)) -> dict[str, Any]:
        """Turn compound names or CIDs into SMILES.

        PubChem lookup existed only in the CLI, so anyone working in the
        window had to find a SMILES string elsewhere and paste it in --
        for compounds the toolkit could already fetch by name.

        No SDF is requested: the ligand box wants a SMILES line, and
        asking for structures as well would make a ten-name lookup slow
        for nothing.
        """
        from .. import pubchem

        raw = payload.get("queries") or []
        if isinstance(raw, str):
            raw = [line for line in raw.splitlines()]
        queries = [str(q).strip() for q in raw if str(q).strip()]
        if not queries:
            raise HTTPException(status_code=400, detail="name at least one compound")
        if len(queries) > 50:
            raise HTTPException(
                status_code=400,
                detail=(
                    f"{len(queries)} compounds at once. PubChem asks for no more "
                    "than five requests a second, so the app caps a lookup at 50; "
                    "use `vinakit fetch` for a larger library."
                ),
            )

        found, failed = pubchem.fetch_many(queries, with_sdf=False)
        return {
            "found": [
                {
                    "query": c.query,
                    "cid": c.cid,
                    "name": c.label,
                    "smiles": c.smiles,
                    "formula": c.formula,
                    "molecular_weight": c.molecular_weight,
                    "url": c.url,
                }
                for c in found
            ],
            "failed": [
                {"query": f.query, "reason": f.reason, "kind": f.kind} for f in failed
            ],
        }

    @app.post("/api/site/preview")
    def site_preview(payload: dict[str, Any] = Body(...)) -> dict[str, Any]:
        """The grid box a site specification would produce, without running.

        Choosing a site blind -- typing coordinates into a form and hoping
        -- is how a run ends up searching the wrong face of a protein, or a
        volume Vina cannot sample. This computes the same box the pipeline
        would, in process and in milliseconds, so the UI can draw it over
        the structure while the choice is still being made. It writes
        nothing and creates no run directory, unlike ``/api/runs/box``.
        """
        from .. import gridbox

        path = safe_path(str(payload.get("path") or ""))
        if not path.is_file():
            raise HTTPException(status_code=404, detail=f"no such file: {path}")

        mode = str(payload.get("mode") or "ligand")
        model = int(payload.get("model") or 1)

        try:
            structure = load_structure(path)
        except Exception as error:
            raise HTTPException(
                status_code=400, detail=f"could not read the structure: {error}"
            ) from error

        try:
            if mode == "blind":
                candidate = gridbox.blind_candidate(structure, model=model)
                grid = gridbox.box_from_candidate(candidate, structure, model=model)
            elif mode == "residues":
                specs = [
                    s.strip()
                    for s in str(payload.get("residues") or "").replace(";", ",").split(",")
                    if s.strip()
                ]
                if not specs:
                    return {"ok": False, "error": "name at least one residue"}
                candidate = gridbox.candidate_from_residues(
                    structure, specs, model=model
                )
                grid = gridbox.box_from_candidate(candidate, structure, model=model)
            elif mode == "ligand":
                wanted = str(payload.get("ligand") or "").strip().upper()
                candidates = gridbox.find_ligand_candidates(
                    structure, model=model, buffer_het=defaults.BUFFER_HET
                )
                if not candidates:
                    return {
                        "ok": False,
                        "error": "no bound ligand large enough to mark a site",
                    }
                chosen = next(
                    (c for c in candidates if wanted and wanted in c.label.upper()),
                    candidates[0],
                )
                grid = gridbox.box_from_candidate(chosen, structure, model=model)
            elif mode == "box":
                centre = payload.get("center") or {}
                size = payload.get("size") or {}
                try:
                    centre_vec = (
                        float(centre["x"]), float(centre["y"]), float(centre["z"])
                    )
                    size_vec = (float(size["x"]), float(size["y"]), float(size["z"]))
                except (KeyError, TypeError, ValueError):
                    return {"ok": False, "error": "give a centre and a size"}
                if min(size_vec) <= 0:
                    return {"ok": False, "error": "every box side must be positive"}
                # A hand-entered box still goes through the same machinery,
                # so that it is checked and described exactly like a derived
                # one rather than being trusted because it was typed.
                candidate = gridbox.blind_candidate(structure, model=model)
                grid = gridbox.box_from_candidate(
                    candidate,
                    structure,
                    model=model,
                    override_center=centre_vec,
                    override_size=size_vec,
                )
            else:
                raise HTTPException(status_code=400, detail=f"unknown mode {mode!r}")
        except gridbox.SiteNotFound as error:
            return {"ok": False, "error": str(error)}
        except HTTPException:
            raise
        except Exception as error:
            return {"ok": False, "error": str(error)}

        lining = list(grid.site_residues)
        if mode == "box":
            # A box typed by hand inherits the whole-protein candidate's
            # residue list, which would claim every residue in the
            # structure lines the site. Report what is actually inside the
            # box the user drew instead.
            lining = _residues_in_box(structure, grid, model=model)

        return {
            "ok": True,
            "box": {
                "center_x": grid.center[0],
                "center_y": grid.center[1],
                "center_z": grid.center[2],
                "size_x": grid.size[0],
                "size_y": grid.size[1],
                "size_z": grid.size[2],
            },
            "source": grid.source,
            "detail": grid.detail,
            "volume": grid.volume,
            "recommended_exhaustiveness": grid.recommended_exhaustiveness,
            "site_residues": lining,
            "clamped": grid.clamped,
            "warnings": grid.warnings,
        }

    @app.post("/api/structure/fetch")
    def fetch_structure(payload: dict[str, Any] = Body(...)) -> dict[str, Any]:
        """Download a PDB entry and describe what is in it.

        This runs before any job, so the structure can be looked at and the
        binding site chosen from what the file actually contains, rather
        than typing an ID and hoping. The entry is cached in the workspace,
        and the path returned is the one a run should then be given.
        """
        raw = str(payload.get("pdb_id") or "").strip()
        given_path = str(payload.get("path") or "").strip()
        predicted = None

        if given_path:
            # An uploaded structure gets the same inspection as a fetched
            # one. Without it, a file with no bound ligand looks fine right
            # up until the run refuses to guess a site.
            path = safe_path(given_path)
            if not path.is_file():
                raise HTTPException(status_code=404, detail="no such file")
            text = path.read_text(errors="replace")
            pdb_id = path.stem
        elif raw:
            from .. import alphafold as alphafold_mod

            cache = current_root() / "structures"
            cache.mkdir(parents=True, exist_ok=True)

            if alphafold_mod.looks_like_alphafold(raw):
                # A UniProt accession means the predicted model. The two
                # namespaces cannot collide, so this needs no switch in
                # the interface: the box accepts either and says which it
                # got.
                try:
                    model = alphafold_mod.fetch_alphafold(
                        raw, cache_dir=cache
                    )
                except FileNotFoundError as exc:
                    raise HTTPException(
                        status_code=404, detail=str(exc)
                    ) from exc
                except (RuntimeError, ValueError) as exc:
                    raise HTTPException(
                        status_code=502, detail=str(exc)
                    ) from exc
                path = model.path
                text = path.read_text(errors="replace")
                pdb_id = model.entry_id
                predicted = model
            elif pdbio.looks_like_pdb_id(raw):
                pdb_id = pdbio.normalise_pdb_id(raw)
                try:
                    text, path = pdbio.fetch_pdb(pdb_id, cache_dir=cache)
                except FileNotFoundError as exc:
                    raise HTTPException(
                        status_code=404, detail=str(exc)
                    ) from exc
                except (RuntimeError, ValueError) as exc:
                    raise HTTPException(
                        status_code=502, detail=str(exc)
                    ) from exc
            else:
                raise HTTPException(
                    status_code=400,
                    detail=(
                        f"{raw!r} is neither a PDB ID nor a UniProt "
                        "accession. Expected four characters starting with "
                        "a digit, such as 1M17, or an accession such as "
                        "P00533 for the AlphaFold prediction."
                    ),
                )
        else:
            raise HTTPException(
                status_code=400, detail="give a PDB ID or an uploaded path"
            )

        try:
            structure = pdbio.parse_pdb(text, path=path, pdb_id=pdb_id)
        except Exception as exc:  # a malformed entry, rare but real
            raise HTTPException(
                status_code=422,
                detail=f"{pdb_id} downloaded but could not be parsed: {exc}",
            ) from exc

        # Candidate sites: a bound ligand is usually the best marker, so
        # report them biggest-first with enough detail to choose between
        # them. Buffer components are flagged rather than hidden.
        hetero = []
        for residue in structure.het_residues():
            hetero.append(
                {
                    "resname": residue.resname,
                    "chain": residue.chain,
                    "resseq": residue.resseq,
                    "n_atoms": len(residue.atoms),
                    "label": f"{residue.chain}:{residue.resseq}",
                    "likely_buffer": residue.resname in defaults.BUFFER_HET,
                }
            )
        hetero.sort(key=lambda h: (h["likely_buffer"], -h["n_atoms"]))

        chains = []
        for chain in structure.chains():
            sequence = structure.observed_sequence(chain)
            chains.append(
                {
                    "chain": chain,
                    "n_residues": len(sequence),
                    "sequence_preview": sequence[:60],
                }
            )

        return {
            "pdb_id": pdb_id,
            "predicted": (
                None
                if predicted is None
                else {
                    "accession": predicted.accession,
                    "entry_id": predicted.entry_id,
                    "version": predicted.version,
                    "gene": predicted.gene,
                    "description": predicted.description,
                    "organism": predicted.organism,
                    "mean_plddt": round(predicted.mean_plddt, 1),
                    "fraction_very_high": predicted.fraction_very_high,
                    "fraction_confident": predicted.fraction_confident,
                    "fraction_low": predicted.fraction_low,
                    "fraction_very_low": predicted.fraction_very_low,
                    "notes": predicted.notes,
                }
            ),
            "path": str(path),
            "title": structure.header.get("TITLE", ""),
            "classification": structure.header.get("HEADER", ""),
            "method": structure.method,
            "resolution": structure.resolution,
            "n_models": structure.n_models,
            "chains": chains,
            "hetero": hetero,
            "n_waters": len(structure.waters()),
            "has_site_records": bool(structure.sites),
            "bytes": path.stat().st_size,
        }

    # -- publication figures ----------------------------------------------

    @app.get("/api/runs/{run_id}/figures")
    def list_figures(run_id: str) -> dict[str, Any]:
        """Which figures this run has the data for."""
        directory = run_dir(run_id)
        try:
            data = figures_mod.load_run(directory)
        except figures_mod.FigureError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        return {
            "run_id": run_id,
            "figures": figures_mod.catalogue(data),
            "formats": list(figures_mod.FORMATS),
            "vector_formats": list(figures_mod.VECTOR_FORMATS),
        }

    @app.post("/api/runs/{run_id}/figures")
    def make_figures(
        run_id: str, payload: dict[str, Any] = Body(...)
    ) -> dict[str, Any]:
        """Render the chosen figures at publication settings."""
        directory = run_dir(run_id)
        keys = payload.get("keys") or []
        if not isinstance(keys, list) or not keys:
            raise HTTPException(status_code=400, detail="choose at least one figure")
        try:
            rendered = figures_mod.render(
                directory,
                [str(k) for k in keys],
                fmt=str(payload.get("format") or "svg"),
                dpi=int(payload.get("dpi") or 300),
                transparent=bool(payload.get("transparent")),
            )
        except figures_mod.FigureError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        return {"run_id": run_id, "results": rendered}

    @app.post("/api/runs/{run_id}/composite")
    def make_composite(
        run_id: str, payload: dict[str, Any] = Body(...)
    ) -> dict[str, Any]:
        """Assemble chosen panels into one lettered figure at a column width.

        A paper carries one figure with panels a, b, c that a caption refers
        to, not nine separate plots. ``images`` lets the browser contribute
        the 3D pocket view as a panel, since nothing on the Python side can
        render a protein.
        """
        directory = run_dir(run_id)
        keys = [str(k) for k in (payload.get("keys") or [])]
        images = payload.get("images") or []
        if not keys and not images:
            raise HTTPException(status_code=400, detail="choose at least one panel")
        try:
            result = figures_mod.render_composite(
                directory,
                keys,
                fmt=str(payload.get("format") or "pdf"),
                dpi=int(payload.get("dpi") or 300),
                width=str(payload.get("width") or "double"),
                transparent=bool(payload.get("transparent")),
                name=str(payload.get("name") or "figure"),
                images=images,
            )
        except figures_mod.FigureError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        return {"run_id": run_id, **result}

    @app.get("/api/figure")
    def get_figure(path: str = Query(...)):
        """Serve a rendered figure, inline for preview or as a download."""
        resolved = safe_path(path)
        if not resolved.is_file():
            raise HTTPException(status_code=404, detail="no such figure")
        media = {
            ".svg": "image/svg+xml",
            ".png": "image/png",
            ".pdf": "application/pdf",
            ".tiff": "image/tiff",
            ".eps": "application/postscript",
        }.get(resolved.suffix.lower(), "application/octet-stream")
        return FileResponse(resolved, media_type=media, filename=resolved.name)

    # -- format conversion -------------------------------------------------

    @app.post("/api/convert/mol2")
    def convert_mol2(payload: dict[str, Any] = Body(...)) -> dict[str, Any]:
        """Convert structures to SYBYL mol2.

        The record returned says how the bond orders were arrived at, which
        is the difference between a usable mol2 and one whose atom types
        are guesswork.
        """
        raw_paths = payload.get("paths") or []
        if isinstance(raw_paths, str):
            raw_paths = [raw_paths]
        if not raw_paths:
            raise HTTPException(status_code=400, detail="choose at least one file")

        sources = [safe_path(str(p)) for p in raw_paths]
        missing = [str(p) for p in sources if not p.is_file()]
        if missing:
            raise HTTPException(
                status_code=404, detail=f"no such file: {missing[0]}"
            )

        poses = payload.get("poses")
        charges = str(payload.get("charges") or "gasteiger")
        explicit_out = (
            safe_path(str(payload["out_dir"])) if payload.get("out_dir") else None
        )

        # "Written beside the source" has to mean each source, not the
        # first one. A selection spanning poses/, docked/ and ligands/ was
        # all being written into whichever folder happened to come first,
        # so files appeared somewhere the panel had not promised.
        records = []
        out_dirs: list[str] = []
        if explicit_out:
            records = convert_mod.to_mol2_many(
                sources, explicit_out, poses=int(poses) if poses else None,
                charges=charges,
            )
            out_dirs.append(str(explicit_out))
        else:
            grouped: dict[Path, list[Path]] = {}
            for source in sources:
                grouped.setdefault(source.parent, []).append(source)
            for parent, group in grouped.items():
                target_dir = parent / "mol2"
                records.extend(
                    convert_mod.to_mol2_many(
                        group, target_dir, poses=int(poses) if poses else None,
                        charges=charges,
                    )
                )
                out_dirs.append(str(target_dir))

        return {
            "out_dir": out_dirs[0] if len(out_dirs) == 1 else None,
            "out_dirs": out_dirs,
            "results": [r.as_dict() for r in records],
        }

    @app.get("/api/runs/{run_id}/methods")
    def run_methods(
        run_id: str, fmt: str = "markdown", caveat: bool = True
    ):
        """Methods prose and citations derived from the run's own record."""
        from .. import methods as methods_mod

        directory = run_dir(run_id)
        report = methods_mod.build(directory)
        if not report.paragraphs:
            raise HTTPException(
                status_code=404,
                detail=(
                    "This run has no summary or resolved configuration, so "
                    "there is nothing to describe."
                ),
            )
        return {
            "text": (
                report.markdown(caveat=caveat)
                if fmt == "markdown"
                else report.text(caveat=caveat)
            ),
            "paragraphs": report.paragraphs,
            "references": [
                {
                    "key": r.key,
                    "text": r.formatted(),
                    "annual": r.annual,
                    "software": r.software,
                }
                for r in report.references
            ],
            "gaps": report.gaps,
            "verify_note": methods_mod.cit.VERIFY_NOTE,
            "caveat": methods_mod.SCORE_CAVEAT,
        }

    @app.get("/api/runs/{run_id}/contacts")
    def run_contacts(run_id: str, layout: str = "long"):
        """A run's scores joined to the residues each pose touches.

        Served as CSV text rather than JSON so the browser can hand it
        straight to a download, which is what it is for.
        """
        from .. import export as export_mod

        directory = run_dir(run_id)
        try:
            contacts = export_mod.collect(directory)
        except FileNotFoundError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc

        if not contacts:
            raise HTTPException(
                status_code=404,
                detail=(
                    "This run has no interaction analysis, so there are no "
                    "residues to join the scores to. The scores alone are "
                    "in results.csv."
                ),
            )

        import tempfile

        writer = (
            export_mod.write_wide if layout == "wide" else export_mod.write_long
        )
        with tempfile.TemporaryDirectory() as tmp:
            path = writer(
                contacts, Path(tmp) / "contacts.csv", run_dir=directory
            )
            text = path.read_text()

        name = "contacts_by_ligand" if layout == "wide" else "contacts"
        return Response(
            content=text,
            media_type="text/csv",
            headers={
                "Content-Disposition": (
                    f'attachment; filename="{run_id}_{name}.csv"'
                )
            },
        )

    @app.get("/api/runs/{run_id}/convertible")
    def convertible(run_id: str) -> dict[str, Any]:
        """Files in a run that are worth converting, grouped by what they are."""
        directory = run_dir(run_id)

        def listing(folder: Path, patterns: tuple[str, ...]) -> list[dict[str, Any]]:
            if not folder.is_dir():
                return []
            found: list[dict[str, Any]] = []
            for pattern in patterns:
                for item in sorted(folder.glob(pattern)):
                    found.append(
                        {
                            "name": item.name,
                            "path": str(item),
                            # An SDF states its bonds; a PDBQT does not, and
                            # only Meeko's remark can recover them.
                            "explicit_bonds": item.suffix.lower()
                            in (".sdf", ".mol", ".mol2"),
                        }
                    )
            return found

        return {
            "run_id": run_id,
            "poses": listing(directory / "interactions", ("*.sdf",))
            + listing(directory / "poses", ("*.pdbqt",)),
            "docked": listing(directory / "docked", ("*.pdbqt",)),
            "ligands": listing(directory / "ligands", ("*.pdbqt",)),
            "receptor": listing(
                directory / "receptor", ("*.pdbqt", "*_h.pdb", "*_clean.pdb")
            ),
        }

    # -- uploads -----------------------------------------------------------

    @app.post("/api/upload")
    async def upload(file: UploadFile = File(...)) -> dict[str, Any]:
        """Store an uploaded structure or library inside the workspace."""
        uploads = current_root() / "uploads"
        uploads.mkdir(parents=True, exist_ok=True)
        # Keep the extension (the pipeline dispatches on it) but never trust
        # the rest of the client-supplied name.
        suffix = "".join(Path(file.filename or "upload").suffixes)[:16]
        stem = Path(file.filename or "upload").stem[:64]
        safe_stem = "".join(c for c in stem if c.isalnum() or c in "-_") or "upload"
        target = uploads / f"{safe_stem}{suffix}"
        counter = 1
        while target.exists():
            target = uploads / f"{safe_stem}-{counter}{suffix}"
            counter += 1

        with target.open("wb") as handle:
            shutil.copyfileobj(file.file, handle)

        return {
            "path": str(target),
            "name": target.name,
            "bytes": target.stat().st_size,
        }

    # -- reading finished runs ---------------------------------------------

    @app.get("/api/runs")
    def list_runs() -> dict[str, Any]:
        runs: list[dict[str, Any]] = []
        for entry in sorted(
            current_root().iterdir(), key=lambda p: p.stat().st_mtime, reverse=True
        ):
            if not entry.is_dir() or entry.name == "uploads":
                continue
            runs.append(
                {
                    "id": entry.name,
                    "path": str(entry),
                    "modified": entry.stat().st_mtime,
                    "has_results": (entry / "results.csv").exists(),
                    "has_summary": (entry / "summary.txt").exists(),
                }
            )
        return {"runs": runs}

    @app.get("/api/runs/{run_id}/results")
    def results(run_id: str) -> dict[str, Any]:
        directory = run_dir(run_id)
        csv_path = directory / "results.csv"
        if not csv_path.exists():
            raise HTTPException(status_code=404, detail="this run has no results.csv")

        with csv_path.open(newline="") as handle:
            rows = [dict(r) for r in csv.DictReader(handle)]

        for row in rows:
            for key, value in list(row.items()):
                row[key] = _coerce(value)

        summary_path = directory / "summary.txt"
        config_path = directory / "config.resolved.yaml"
        summary = summary_path.read_text() if summary_path.exists() else ""
        return {
            "rows": rows,
            "columns": list(rows[0].keys()) if rows else [],
            "summary": summary,
            # The run's own checks, so the table can state what qualifies it
            # rather than leaving that behind a button.
            "caveats": _summary_caveats(summary),
            "config": config_path.read_text() if config_path.exists() else "",
            "vina_conf": (directory / "vina.conf").read_text()
            if (directory / "vina.conf").exists()
            else "",
        }

    @app.get("/api/runs/{run_id}/variants")
    def run_variants(run_id: str) -> dict[str, Any]:
        """The sequence-vs-reference report the run already wrote.

        Read from disk rather than recomputed: the report belongs to the
        receptor as it was prepared, and recomputing it here would silently
        answer a different question if the file on disk came from a
        different structure or a different chain selection. A run made
        before this check existed, or with it switched off, has no file --
        reported as such, not as a clean result.
        """
        directory = run_dir(run_id)
        path = directory / "variants.json"
        if not path.exists():
            return {
                "available": False,
                "reason": "this run has no variants.json: it was made with "
                "--no-mutation-check, or UniProt could not be reached, or it "
                "predates the check. Run `vinakit variants <receptor>` to "
                "check the structure on its own.",
                "chains": [],
            }
        try:
            chains = json.loads(path.read_text())
        except (ValueError, OSError) as exc:
            raise HTTPException(
                status_code=500, detail=f"variants.json is unreadable: {exc}"
            ) from exc
        return {"available": True, "reason": "", "chains": chains}

    @app.post("/api/variants")
    def check_variants_now(payload: dict[str, Any]) -> dict[str, Any]:
        """Check any structure on demand, without running a screen."""
        source = str(payload.get("receptor") or "").strip()
        if not source:
            raise HTTPException(
                status_code=400, detail="give a receptor: a PDB ID or a path"
            )

        candidate = Path(source)
        if candidate.is_absolute() or source.startswith("."):
            source = str(safe_path(candidate))

        chains = payload.get("chains") or None
        site = set(payload.get("site_residues") or []) or None

        try:
            structure = load_structure(source, cache_dir=current_root() / ".cache")
            results = variants_mod.check_structure(
                structure,
                chains=chains,
                cache_dir=current_root() / ".cache",
                site_residues=site,
            )
        except (FileNotFoundError, RuntimeError, ValueError) as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

        return {
            "available": True,
            "reason": "",
            "chains": [r.to_dict() for r in results],
            "summary": variants_mod.summarise(results),
        }

    @app.get("/api/runs/{run_id}/poses")
    def run_poses(run_id: str, max_modes: int = Query(20)) -> dict[str, Any]:
        directory = run_dir(run_id)
        analysis = poses_mod.analyse_run(directory, max_modes=max_modes)
        comparisons = poses_mod.compare_run_to_crystal(analysis)
        payload = analysis.as_dict()
        payload["comparisons"] = [c.as_dict() for c in comparisons]

        _mark_drawable_modes(payload, directory)
        return payload

    @app.get("/api/runs/{run_id}/log")
    def run_log(run_id: str, limit: int = Query(3000)) -> dict[str, Any]:
        """What the pipeline reported while this run was working.

        The tail rather than the whole file: a screening run's log is
        mostly per-ligand progress, and the decisions worth reading back
        are at the ends. `truncated` says so rather than letting a cut
        file read as a complete one.
        """
        limit = max(50, min(int(limit), 20000))
        directory = run_dir(run_id)
        newest = _newest_log(directory)
        if newest is None:
            return {"ok": False, "name": "", "lines": [], "truncated": False}
        try:
            text = newest.read_text(errors="replace")
        except OSError as error:
            return {
                "ok": False,
                "name": newest.name,
                "lines": [],
                "truncated": False,
                "error": str(error),
            }
        lines = text.splitlines()
        return {
            "ok": True,
            "name": newest.name,
            "lines": lines[-limit:],
            "truncated": len(lines) > limit,
        }

    @app.get("/api/runs/{run_id}/interactions")
    def run_interactions(run_id: str) -> dict[str, Any]:
        directory = run_dir(run_id)
        out: dict[str, Any] = {"matrix": [], "types": [], "frequency": []}
        for key, name in (
            ("matrix", "interaction_matrix.csv"),
            ("types", "interaction_matrix_types.csv"),
            ("frequency", "interaction_matrix_residue_frequency.csv"),
        ):
            path = directory / name
            if path.exists():
                with path.open(newline="") as handle:
                    out[key] = [dict(r) for r in csv.DictReader(handle)]
        return out

    @app.get("/api/runs/{run_id}/diagram")
    def diagram(
        run_id: str,
        ligand: str = Query(...),
        pose: int = Query(1),
        include_vdw: bool = Query(False),
        fmt: str = Query("json"),
        theme: str = Query("dark"),
        width: int = Query(760),
        height: int = Query(560),
        cutoff: float = Query(0.0),
        kinds: str = Query(""),
    ):
        """2D interaction diagram for one pose.

        ``theme`` picks the canvas: "dark" to read on screen, "paper" for a
        white background a journal will take without the figure having to be
        redrawn by hand. The size is a parameter because the diagram was
        being drawn at one size and then squeezed into whichever column it
        landed in, which collapsed the residue labels onto each other.
        """
        width = max(360, min(int(width), 2400))
        height = max(300, min(int(height), 2400))
        directory = run_dir(run_id)
        sdf = _find_pose_sdf(directory, ligand, pose)
        if sdf is None:
            raise HTTPException(
                status_code=404,
                detail=(
                    f"no interaction SDF for {ligand} pose {pose}. Interaction "
                    "analysis runs only for the top-ranked poses of a run."
                ),
            )

        # This pose's own contacts where the run recorded them, the
        # per-ligand matrix otherwise. Falling back matters: without it
        # an older run would draw nothing at all rather than what it
        # used to draw.
        per_pose = _residues_for_pose(directory, ligand, pose)
        if per_pose is None:
            by_residue = dict(_residues_for_ligand(directory, ligand))
        else:
            by_residue = {k: set(v) for k, v in per_pose.items()}

        # A distance cutoff adds the residues that line the site but had no
        # interaction typed for them. They are a different question from
        # the detected interactions, so they are marked as such rather than
        # being passed off as contacts.
        near: dict[str, float] = {}
        if cutoff > 0:
            cutoff = max(2.0, min(float(cutoff), 12.0))
            near = _residues_within(directory, sdf, cutoff)
            for label in near:
                # Marked on every residue inside the cutoff, including ones
                # that already have a record. A residue whose only detected
                # entry is a van der Waals contact is otherwise dropped as
                # noise, which would hide residues the user has explicitly
                # asked to see by distance.
                by_residue[label] = set(by_residue.get(label, set())) | {"proximity"}

        # Every type present in this pose, counted before any filtering, so
        # the picker can offer what the pose actually has rather than the
        # full catalogue of types ProLIF knows how to detect -- a checkbox
        # for a type with nothing behind it reads as a failed search.
        available: dict[str, int] = {}
        for found in by_residue.values():
            for kind in found:
                available[kind] = available.get(kind, 0) + 1

        wanted = [part.strip() for part in kinds.split(",") if part.strip()]

        # The atom each interaction runs from, so a spoke starts on the
        # ligand atom involved instead of on the molecule's outline.
        anchors = _interaction_anchors(directory, sdf, by_residue)

        rendered = depict_mod.render(
            sdf,
            by_residue,
            ligand_name=ligand,
            display_names=_residue_names(directory),
            include_vdw=include_vdw,
            kinds=wanted or None,
            anchors=anchors,
            theme=theme if theme in depict_mod.THEMES else "dark",
            width=width,
            height=height,
        )
        if fmt == "svg":
            if not rendered.ok:
                raise HTTPException(status_code=500, detail=rendered.error)
            return Response(content=rendered.svg, media_type="image/svg+xml")
        payload = rendered.as_dict()
        payload["cutoff"] = cutoff if cutoff > 0 else None
        payload["nearest"] = near
        payload["available"] = available
        payload["kinds"] = wanted or None

        # The geometry behind the contacts that were actually drawn, for
        # the 3D view. Filtered to the same residues and types as the
        # figure, so one control governs both and they cannot disagree.
        shown = set(rendered.residues)
        names = _residue_names(directory)
        lines = []
        for entry in anchors:
            if entry["residue"] not in shown:
                continue
            kind = entry["kind"]
            if wanted:
                if kind not in wanted:
                    continue
            elif kind != "proximity" and not include_vdw and kind in depict_mod.NOISY_INTERACTIONS:
                continue
            style = depict_mod.INTERACTION_STYLE.get(kind, {})
            lines.append(
                {
                    **entry,
                    "label": depict_mod._residue_display(entry["residue"], names),
                    "colour": style.get("colour", "#94a3b8"),
                    "type_label": style.get("label", kind),
                }
            )
        payload["lines"] = lines
        payload["labels"] = {
            kind: style.get("label", kind)
            for kind, style in depict_mod.INTERACTION_STYLE.items()
        }
        payload["colours"] = {
            kind: style.get("colour", "#94a3b8")
            for kind, style in depict_mod.INTERACTION_STYLE.items()
        }
        return payload

    @app.get("/api/runs/{run_id}/admet")
    def run_admet(run_id: str, fragment_mode: bool = Query(False)) -> dict[str, Any]:
        """Profile every input compound of a run."""
        directory = run_dir(run_id)
        entries = _library_entries(directory)
        if not entries:
            raise HTTPException(
                status_code=404,
                detail=(
                    "could not recover this run's input library. ADMET "
                    "profiling needs the SMILES that were docked."
                ),
            )
        profiles = admet_mod.profile_many(entries, fragment_mode=fragment_mode)
        return {
            "profiles": [p.as_dict() for p in profiles],
            "caveats": admet_mod.STANDING_CAVEATS,
        }

    @app.post("/api/admet")
    def admet_adhoc(payload: dict[str, Any] = Body(...)) -> dict[str, Any]:
        """Profile SMILES supplied directly, with no run attached."""
        raw = payload.get("smiles") or []
        if isinstance(raw, str):
            raw = [line for line in raw.splitlines() if line.strip()]
        entries: list[tuple[str, str]] = []
        for line in raw:
            parts = str(line).split(None, 1)
            if not parts:
                continue
            entries.append((parts[0], parts[1].strip() if len(parts) > 1 else parts[0]))
        if not entries:
            raise HTTPException(status_code=400, detail="no SMILES supplied")
        profiles = admet_mod.profile_many(
            entries, fragment_mode=bool(payload.get("fragment_mode"))
        )
        return {
            "profiles": [p.as_dict() for p in profiles],
            "caveats": admet_mod.STANDING_CAVEATS,
        }

    # -- raw files for the 3D viewer ---------------------------------------

    @app.get("/api/file")
    def get_file(path: str = Query(...), format: str = Query("")):
        """Serve a structure file from inside the workspace.

        ``format=pdb`` converts a PDBQT on the way out. The 3D viewer needs
        that: PDBQT is AutoDock's own format and no browser molecular viewer
        parses it, so a docked pose served verbatim loads as an empty model
        and simply fails to appear, with no error anywhere.
        """
        resolved = safe_path(path)
        if not resolved.is_file():
            raise HTTPException(status_code=404, detail="no such file")
        if resolved.stat().st_size > 64 * 1024 * 1024:
            raise HTTPException(status_code=413, detail="file is too large to serve")

        text = resolved.read_text(errors="replace")
        if format == "pdb" and resolved.suffix.lower() == ".pdbqt":
            text = pdbqt_to_pdb(text)
        return PlainTextResponse(text, media_type="text/plain")

    @app.get("/api/runs/{run_id}/structures")
    def structures(run_id: str) -> dict[str, Any]:
        """Everything in a run the 3D viewer can load."""
        directory = run_dir(run_id)
        receptor_dir = directory / "receptor"

        def listing(folder: Path, pattern: str) -> list[dict[str, str]]:
            if not folder.is_dir():
                return []
            return [
                {"name": p.name, "path": str(p)}
                for p in sorted(folder.glob(pattern))
            ]

        crystal, resname = poses_mod.find_crystal_ligand(directory)
        return {
            "receptor": listing(receptor_dir, "*.pdb") + listing(receptor_dir, "*.pdbqt"),
            "poses": listing(directory / "poses", "*.pdbqt"),
            "docked": listing(directory / "docked", "*.pdbqt"),
            "crystal_ligand": {"path": str(crystal), "resname": resname}
            if crystal
            else None,
            "box": _parse_vina_conf(directory / "vina.conf"),
        }

    # -- the UI itself -----------------------------------------------------

    # Said at startup, where someone who has just edited the UI will see
    # it. A stale bundle serves a page that looks completely normal, so
    # there is nothing else to notice: the edit simply appears to have
    # done nothing.
    try:
        from .. import webbuild

        bundle = webbuild.bundle_status()
        if bundle.should_report:
            log.warning("browser app: %s", bundle.detail)
            if bundle.newest_source is not None:
                log.warning("  newest source: %s", bundle.newest_source)
    except Exception:  # pragma: no cover - never block the server
        pass

    static = _frontend_dir()
    if static is not None:
        app.mount(
            "/assets",
            StaticFiles(directory=str(static / "assets")),
            name="assets",
        )

        @app.get("/", include_in_schema=False)
        @app.get("/{full_path:path}", include_in_schema=False)
        def spa(full_path: str = ""):
            if full_path.startswith("api/"):
                raise HTTPException(status_code=404, detail="no such endpoint")
            index = static / "index.html"
            if not index.exists():
                return HTMLResponse(_placeholder_page(), status_code=200)
            return FileResponse(index)
    else:

        @app.get("/", include_in_schema=False)
        def placeholder():
            return HTMLResponse(_placeholder_page())

    return app


# ---------------------------------------------------------------------------
# Request translation
# ---------------------------------------------------------------------------


def _screen_args(payload: dict[str, Any], root: Path) -> tuple[list[str], str, Path]:
    """Turn the UI's form into a ``vinakit screen`` command line."""
    source = _structure_source(payload, root)
    ligands = _materialise_ligands(payload, root)
    outdir = _new_run_dir(root, payload.get("name") or source)

    args = [
        "screen",
        source,
        "--ligands",
        str(ligands),
        "-o",
        str(outdir),
        "--non-interactive",
    ]
    args += _common_receptor_args(payload)

    if payload.get("site_ligand"):
        args += ["--site-ligand", str(payload["site_ligand"])]
    if payload.get("site_residues"):
        args += ["--site-residues", ",".join(payload["site_residues"])]
    if payload.get("blind"):
        args.append("--blind")

    centre = payload.get("box_center")
    size = payload.get("box_size")
    if centre and len(centre) == 3:
        args += ["--center", ",".join(str(v) for v in centre)]
    if size and len(size) == 3:
        args += ["--size", ",".join(str(v) for v in size)]

    for flag, key in (
        ("--exhaustiveness", "exhaustiveness"),
        ("--num-modes", "num_modes"),
        ("--seed", "seed"),
        ("--top-n", "top_n"),
        ("--scoring", "scoring"),
        ("--reference-ligands", "reference_ligands"),
    ):
        if payload.get(key) is not None:
            args += [flag, str(payload[key])]

    if payload.get("strict"):
        args.append("--strict")
    if payload.get("no_redock"):
        args.append("--no-redock-native")
    if payload.get("reference_include_cofactors"):
        args.append("--reference-cofactors")

    return args, source, outdir


def _common_receptor_args(payload: dict[str, Any]) -> list[str]:
    args: list[str] = []
    if payload.get("ph") is not None:
        args += ["--ph", str(payload["ph"])]
    if payload.get("chains"):
        args += ["--chains", ",".join(payload["chains"])]
    if payload.get("keep_waters"):
        args.append("--keep-waters")
    if payload.get("keep_het"):
        args += ["--keep-het", ",".join(payload["keep_het"])]
    return args


#: How a validation line appears in a run's summary, e.g.
#: "  [WARN] box-source: blind docking over the whole protein", optionally
#: followed by an indented "-> what to do about it".
_CHECK_LINE = re.compile(r"^\s*\[(WARN|FAIL)\]\s+([a-z0-9-]+):\s*(.+)$", re.I)
_CHECK_DETAIL = re.compile(r"^\s*->\s*(.+)$")


def _summary_caveats(summary: str) -> list[dict[str, str]]:
    """The run's own validation warnings, as structured entries.

    These are written into summary.txt, which the app showed only behind a
    "Show report" button. That is the wrong place for them: the single most
    important thing about a blind run -- that its scores are not comparable
    between ligands -- was hidden one click away from the ranked table it
    invalidates. Pulling them out lets the table carry them.

    Duplicates are dropped. The same condition is reported by more than one
    check (box-geometry repeats what box-volume already said), and a stack
    of four warnings saying one thing trains people to skip all of them.
    """
    caveats: list[dict[str, str]] = []
    kept: list[str] = []
    lines = summary.splitlines()
    for index, line in enumerate(lines):
        match = _CHECK_LINE.match(line)
        if not match:
            continue
        level, code, message = match.groups()
        message = message.strip()
        # One condition is reported by several checks, each phrased a
        # little differently: box-geometry restates, at length, what
        # box-source already said in a sentence. Treat a message that
        # starts with one already kept -- or that one already kept starts
        # with -- as the same finding, keeping whichever came first, since
        # the checks are written most-specific first.
        if any(
            message.startswith(earlier) or earlier.startswith(message)
            for earlier in kept
        ):
            continue
        kept.append(message)
        detail = ""
        if index + 1 < len(lines):
            follows = _CHECK_DETAIL.match(lines[index + 1])
            if follows:
                detail = follows.group(1).strip()
        caveats.append(
            {
                "level": level.lower(),
                "code": code.lower(),
                "message": message,
                "detail": detail,
            }
        )
    return caveats


def _pose_coordinates(sdf: Path) -> list[tuple[float, float, float]]:
    """Heavy-atom coordinates of the first molecule in an SDF.

    Parsed directly rather than through RDKit: this needs positions only,
    and a pose that RDKit refuses to sanitise should still be measurable.
    """
    points: list[tuple[float, float, float]] = []
    try:
        lines = sdf.read_text().splitlines()
    except OSError:
        return points
    if len(lines) < 4:
        return points
    try:
        n_atoms = int(lines[3][0:3])
    except (ValueError, IndexError):
        return points
    for raw in lines[4 : 4 + n_atoms]:
        parts = raw.split()
        if len(parts) < 4:
            continue
        element = parts[3]
        if element == "H":
            continue
        try:
            points.append((float(parts[0]), float(parts[1]), float(parts[2])))
        except ValueError:
            continue
    return points


def _residues_within(
    directory: Path, sdf: Path, cutoff: float
) -> dict[str, float]:
    """Receptor residues with any heavy atom within ``cutoff`` of the pose.

    This is the question "what is near the ligand", which is separate from
    "what interaction was detected". ProLIF types an interaction by its own
    geometry per type; a plain distance says which residues line the site,
    including the ones making nothing in particular. Returns the closest
    approach per residue so the caller can report it.
    """
    points = _pose_coordinates(sdf)
    if not points:
        return {}

    folder = directory / "receptor"
    source = None
    for name in ("receptor_h_ordered.pdb", "receptor_clean.pdb", "receptor_h.pdb"):
        if (folder / name).exists():
            source = folder / name
            break
    if source is None:
        return {}

    try:
        from ..pdbio import load_structure as _load

        structure = _load(source)
        residues = structure.polymer_residues(1)
    except Exception:
        return {}

    # A bounding box around the ligand, widened by the cutoff, skips almost
    # every residue in the protein before any distance is computed.
    limit = float(cutoff)
    lo = [min(p[i] for p in points) - limit for i in range(3)]
    hi = [max(p[i] for p in points) + limit for i in range(3)]
    squared = limit * limit

    near: dict[str, float] = {}
    for residue in residues:
        best = None
        for atom in residue.atoms:
            if getattr(atom, "is_hydrogen", False):
                continue
            x, y, z = atom.x, atom.y, atom.z
            if not (lo[0] <= x <= hi[0] and lo[1] <= y <= hi[1] and lo[2] <= z <= hi[2]):
                continue
            for px, py, pz in points:
                d2 = (x - px) ** 2 + (y - py) ** 2 + (z - pz) ** 2
                if d2 <= squared and (best is None or d2 < best):
                    best = d2
        if best is not None:
            near[residue.label] = round(best**0.5, 2)
    return near


#: Which ligand and receptor elements an interaction of each type can
#: plausibly run between. ProLIF reports that a residue makes a given
#: interaction, not which pair of atoms satisfied the criterion, so the
#: pair is recovered here by taking the closest approach between the atoms
#: that type of interaction is even capable of using. For a hydrogen bond
#: or a salt bridge that recovers the donor-acceptor pair; for a
#: hydrophobic contact, the carbons in contact. It is a reconstruction, and
#: the figures that use it say so.
INTERACTION_ATOMS: dict[str, tuple[set[str], set[str]]] = {
    "hbond_donor": ({"N", "O", "S"}, {"N", "O", "S"}),
    "hbond_acceptor": ({"N", "O", "S"}, {"N", "O", "S"}),
    "waterbridge": ({"N", "O", "S"}, {"N", "O", "S"}),
    "cationic": ({"N", "O"}, {"N", "O"}),
    "anionic": ({"N", "O"}, {"N", "O"}),
    "hydrophobic": ({"C", "S", "F", "CL", "BR", "I"}, {"C", "S"}),
    "pistacking": ({"C", "N"}, {"C", "N"}),
    "pication": ({"C", "N"}, {"C", "N", "O"}),
    "halogenbond": ({"F", "CL", "BR", "I"}, {"N", "O", "S"}),
    "metal": ({"N", "O", "S"}, set()),
}


def _ligand_heavy_atoms(sdf: Path) -> list[tuple[str, tuple[float, float, float]]]:
    """Heavy atoms of a pose as (element, xyz), in the order RDKit draws them.

    The order matters: the 2D diagram anchors each spoke on an atom by
    index, and those indices come from the molecule with hydrogens removed.
    Reading the SDF by hand in the same way keeps one index space for the
    drawing and the geometry. RDKit is not used because a pose it refuses
    to sanitise should still be measurable.
    """
    atoms: list[tuple[str, tuple[float, float, float]]] = []
    try:
        lines = sdf.read_text().splitlines()
    except OSError:
        return atoms
    if len(lines) < 4:
        return atoms
    try:
        n_atoms = int(lines[3][0:3])
    except (ValueError, IndexError):
        return atoms
    for raw in lines[4 : 4 + n_atoms]:
        parts = raw.split()
        if len(parts) < 4:
            continue
        element = parts[3]
        if element == "H":
            continue
        try:
            atoms.append((element.upper(), (float(parts[0]), float(parts[1]), float(parts[2]))))
        except ValueError:
            continue
    return atoms


def _receptor_source(directory: Path) -> Optional[Path]:
    """The protonated receptor a run's interactions were computed against."""
    folder = directory / "receptor"
    for name in ("receptor_h_ordered.pdb", "receptor_clean.pdb", "receptor_h.pdb"):
        if (folder / name).exists():
            return folder / name
    return None


def _interaction_anchors(
    directory: Path,
    sdf: Path,
    by_residue: dict[str, set[str]] | dict[str, list[str]],
) -> list[dict[str, Any]]:
    """The atom pair behind each detected interaction, with its distance.

    One entry per residue and interaction type: the closest approach
    between atoms that type of interaction could run between. This is what
    lets the 3D view draw a measured dashed line instead of a decorative
    one, and what lets the 2D map start its spoke on the ligand atom
    involved rather than somewhere on the molecule's outline.
    """
    ligand_atoms = _ligand_heavy_atoms(sdf)
    source = _receptor_source(directory)
    if not ligand_atoms or source is None or not by_residue:
        return []

    try:
        from ..pdbio import load_structure as _load

        residues = {r.label: r for r in _load(source).polymer_residues(1)}
    except Exception:
        return []

    anchors: list[dict[str, Any]] = []
    for label in sorted(by_residue):
        residue = residues.get(label)
        if residue is None:
            continue
        heavy = [a for a in residue.atoms if not getattr(a, "is_hydrogen", False)]
        if not heavy:
            continue
        for kind in sorted(by_residue[label]):
            lig_ok, rec_ok = INTERACTION_ATOMS.get(kind, (set(), set()))

            best = None
            for index, (element, point) in enumerate(ligand_atoms):
                if lig_ok and element not in lig_ok:
                    continue
                for atom in heavy:
                    other = (atom.element or atom.name[:1]).strip().upper()
                    if rec_ok and other not in rec_ok:
                        continue
                    d2 = (
                        (point[0] - atom.x) ** 2
                        + (point[1] - atom.y) ** 2
                        + (point[2] - atom.z) ** 2
                    )
                    if best is None or d2 < best[0]:
                        best = (d2, index, point, atom)

            if best is None:
                # No atom pair of the right elements: fall back to the
                # closest heavy atoms of any kind rather than dropping the
                # interaction, which would quietly lose a real contact.
                for index, (_element, point) in enumerate(ligand_atoms):
                    for atom in heavy:
                        d2 = (
                            (point[0] - atom.x) ** 2
                            + (point[1] - atom.y) ** 2
                            + (point[2] - atom.z) ** 2
                        )
                        if best is None or d2 < best[0]:
                            best = (d2, index, point, atom)
            if best is None:
                continue

            d2, index, point, atom = best
            anchors.append(
                {
                    "residue": label,
                    "kind": kind,
                    "atom_index": index,
                    "ligand": [round(c, 3) for c in point],
                    "receptor": [round(atom.x, 3), round(atom.y, 3), round(atom.z, 3)],
                    "receptor_atom": atom.name.strip(),
                    "distance": round(d2 ** 0.5, 2),
                }
            )
    return anchors


def _residue_names(directory: Path) -> dict[str, str]:
    """Map 'A:721' to 'THR' for every polymer residue of a run's receptor.

    Interaction labels carry chain and number only, because that is the one
    identity that survives a renumbering. A figure needs the name too: a
    reader cannot tell a gatekeeper threonine from a hinge methionine by
    number alone. Returns an empty map if the receptor cannot be read, and
    the diagram then falls back to chain and number.
    """
    folder = directory / "receptor"
    for name in (
        "receptor_h_ordered.pdb",
        "receptor_clean.pdb",
        "receptor_h.pdb",
    ):
        candidate = folder / name
        if not candidate.exists():
            continue
        try:
            from ..pdbio import load_structure as _load

            structure = _load(candidate)
            return {
                residue.label: residue.resname.strip()
                for residue in structure.polymer_residues(1)
            }
        except Exception:
            return {}
    return {}


def _residues_in_box(structure, grid, *, model: int = 1) -> list[str]:
    """Polymer residues with any heavy atom inside the grid box.

    Used for a hand-entered box, where there is no site candidate to take a
    residue list from. Reporting the box's actual contents is what tells
    the user whether the coordinates they typed landed on the pocket they
    meant or on empty solvent.
    """
    cx, cy, cz = grid.center
    hx, hy, hz = (side / 2.0 for side in grid.size)
    labels: list[str] = []
    for residue in structure.polymer_residues(model):
        for atom in residue.atoms:
            if atom.is_hydrogen:
                continue
            if (
                abs(atom.x - cx) <= hx
                and abs(atom.y - cy) <= hy
                and abs(atom.z - cz) <= hz
            ):
                labels.append(f"{residue.chain}:{residue.resseq}")
                break
    return labels


def _structure_source(payload: dict[str, Any], root: Path) -> str:
    """A PDB ID or an uploaded file path."""
    if payload.get("receptor_path"):
        path = Path(payload["receptor_path"]).expanduser().resolve()
        if root not in path.parents and path != root:
            raise ValueError("receptor path is outside the workspace")
        return str(path)
    pdb_id = str(payload.get("pdb_id") or "").strip()
    if not pdb_id:
        raise ValueError("give either a PDB ID or an uploaded receptor file")
    return pdb_id


def _materialise_ligands(payload: dict[str, Any], root: Path) -> Path:
    """Get the library onto disk, whether typed in or uploaded."""
    if payload.get("ligands_path"):
        path = Path(payload["ligands_path"]).expanduser().resolve()
        if not path.exists():
            raise ValueError(f"ligand file not found: {path}")
        return path

    text = str(payload.get("ligands_text") or "").strip()
    if not text:
        raise ValueError("no ligands supplied")

    uploads = root / "uploads"
    uploads.mkdir(parents=True, exist_ok=True)
    handle = tempfile.NamedTemporaryFile(
        "w", suffix=".smi", prefix="library-", dir=uploads, delete=False
    )
    with handle:
        handle.write(text if text.endswith("\n") else text + "\n")
    return Path(handle.name)


def _new_run_dir(root: Path, label: str) -> Path:
    import re
    from datetime import datetime

    stem = re.sub(r"[^A-Za-z0-9_-]+", "-", str(label)).strip("-")[:40] or "run"
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    path = root / f"{stem}-{stamp}"
    counter = 1
    while path.exists():
        path = root / f"{stem}-{stamp}-{counter}"
        counter += 1
    return path


# ---------------------------------------------------------------------------
# Reading what a run produced
# ---------------------------------------------------------------------------


def _coerce(value: str) -> Any:
    """CSV gives strings; the UI wants numbers it can sort."""
    if value is None or value == "":
        return None
    text = str(value).strip()
    lowered = text.lower()
    if lowered in {"true", "yes"}:
        return True
    if lowered in {"false", "no"}:
        return False
    try:
        if text.lstrip("-+").isdigit():
            return int(text)
        return float(text)
    except ValueError:
        return text


def _newest_log(directory: Path) -> Optional[Path]:
    """The log a finished run left behind, if it left one.

    The Progress page used to show "No run yet" for a run that had
    finished -- its own log was on disk the whole time. That page is where
    every automatic choice the pipeline made is reported, and a run's
    choices are exactly what you want to read back weeks later when the
    numbers need explaining. Losing them when the session ended made the
    page useful only while you were already watching.
    """
    folder = directory / "logs"
    if not folder.is_dir():
        return None
    files = [path for path in folder.glob("*.log") if path.is_file()]
    if not files:
        return None
    return max(files, key=lambda path: path.stat().st_mtime)


def _fold_name(name: str) -> str:
    """One spelling for a ligand, whichever one the caller holds.

    The pipeline writes a display name -- "gefitinib [protomer 2/2]" --
    into the results table and the interaction matrix, and a
    filesystem-safe form -- "gefitinib_protomer2of2" -- into every file
    name. Folding "2of2" to "22" and dropping everything that is not a
    letter or a digit brings the two together. Three callers need this and
    each used to carry its own copy, which is how they drift apart.
    """
    folded = re.sub(r"(\d+)\s*of\s*(\d+)", r"\1\2", str(name).lower())
    return re.sub(r"[^a-z0-9]+", "", folded)


def _interaction_poses(directory: Path) -> set[tuple[str, int]]:
    """Which (folded ligand, pose) pairs have an interaction SDF on disk.

    `_find_pose_sdf` answers this for one pose, but whenever the literal
    file name misses it falls back to listing and folding the whole
    directory -- and it misses for every pose but the ones analysis ran
    on. Asking it per mode therefore turns one pose list into a directory
    listing per mode. This reads the folder once instead.

    Both readings of a file name are recorded, because the trailing
    "_out" is part of the pose-file convention and not of the ligand:
    "x_out_pose1.sdf" is registered for "x" and for "x_out", so a ligand
    that genuinely ends in "_out" is not missed.
    """
    folder = directory / "interactions"
    if not folder.is_dir():
        return set()
    found: set[tuple[str, int]] = set()
    for path in folder.glob("*.sdf"):
        match = re.match(r"^(.*)_pose(\d+)$", path.stem)
        if not match:
            continue
        head, number = match.group(1), int(match.group(2))
        for spelling in {head, re.sub(r"_out$", "", head)}:
            found.add((_fold_name(spelling), number))
    return found


def _mark_drawable_modes(payload: dict[str, Any], directory: Path) -> None:
    """Flag the modes the 2D diagram can actually be drawn for.

    Interaction analysis runs on a run's ranked poses, not on all nine of
    every compound's, so a pose picker built from the mode list alone
    offers eight options that answer 404 and one that works, with nothing
    to tell them apart until you pick one. The run knows which is which,
    so it says so here instead of leaving the client to find out by
    asking.

    The answer has to match `_find_pose_sdf`, which is what the diagram
    endpoint goes on to use: a mode marked drawable that it cannot find is
    an option that fails when picked, and one marked otherwise is a pose
    hidden from the user though the figure exists.
    """
    drawable = _interaction_poses(directory)
    for entry in payload.get("ligands", []):
        key = _fold_name(entry.get("ligand", ""))
        for mode in entry.get("modes", []):
            mode["has_interactions"] = (key, mode.get("mode")) in drawable


def _find_pose_sdf(directory: Path, ligand: str, pose: int) -> Optional[Path]:
    """The interaction SDF for one ligand's pose.

    The two spellings of a ligand have to be reconciled here. The results
    table and every caller that reads from it use the display name the
    pipeline assigns -- "gefitinib [protomer 2/2]" -- while pose files use
    a filesystem-safe form, "gefitinib_protomer2of2_out_pose1.sdf". A
    literal match never succeeds for a protomer, and the display name
    contains a slash, so using it in a glob asks for a file in a directory
    that does not exist. Every diagram request for a protomer was
    answering 404 as a result, which read as "this pose has no interaction
    analysis" when the analysis was there all along.

    Both sides are folded the same way `_residues_for_ligand` folds them.
    """
    folder = directory / "interactions"
    if not folder.is_dir():
        return None

    candidates = [
        folder / f"{ligand}_out_pose{pose}.sdf",
        folder / f"{ligand}_pose{pose}.sdf",
    ]
    for candidate in candidates:
        if candidate.exists():
            return candidate

    wanted = _fold_name(ligand)
    suffixes = (_fold_name(f"_out_pose{pose}"), _fold_name(f"_pose{pose}"))
    for path in sorted(folder.glob("*.sdf")):
        stem = _fold_name(path.stem)
        for suffix in suffixes:
            if stem == wanted + suffix:
                return path
    return None


def _residues_for_pose(
    directory: Path, ligand: str, pose: int
) -> Optional[dict[str, list[str]]]:
    """One pose's own contacts, if the run recorded them.

    Returns None when the run has no per-pose file, which is every run
    made before the pipeline started writing one. The caller then falls
    back to the per-ligand matrix, so an old run keeps drawing its best
    pose exactly as it did.
    """
    path = directory / "pose_interactions.csv"
    if not path.is_file():
        return None

    wanted = _fold_name(ligand)
    by_residue: dict[str, list[str]] = {}
    try:
        with path.open(newline="") as handle:
            for row in csv.DictReader(handle):
                if _fold_name(row.get("ligand", "")) != wanted:
                    continue
                try:
                    if int(row.get("pose", "0")) != int(pose):
                        continue
                except (TypeError, ValueError):
                    continue
                label = (row.get("residue") or "").strip()
                if not label:
                    continue
                types = [t for t in (row.get("types") or "").split(",") if t]
                by_residue[label] = types
    except OSError:
        return None
    return by_residue


def _residues_for_ligand(directory: Path, ligand: str) -> dict[str, list[str]]:
    """Recover one ligand's contacts from the run's interaction matrix.

    The matrix is written with **ligands as rows and residues as columns**,
    and its first column header is empty. Ligand names there carry the
    variant suffix the pipeline assigns -- "gefitinib [protomer 2/2]" --
    whereas pose files use a filesystem-safe form,
    "gefitinib_protomer2of2". Both spellings are accepted so a caller can
    pass whichever one it happens to hold.
    """
    types_csv = directory / "interaction_matrix_types.csv"
    if not types_csv.exists():
        return {}

    wanted = _fold_name(ligand)

    with types_csv.open(newline="") as handle:
        rows = list(csv.reader(handle))

    if not rows:
        return {}

    header = rows[0]
    residues = header[1:]

    for row in rows[1:]:
        if not row:
            continue
        if _fold_name(row[0]) != wanted:
            continue
        by_residue: dict[str, list[str]] = {}
        for residue, cell in zip(residues, row[1:]):
            if not cell or not cell.strip():
                continue
            kinds = [
                k.strip()
                for k in str(cell).replace(";", ",").split(",")
                if k.strip()
            ]
            if kinds:
                by_residue[residue.strip()] = kinds
        return by_residue

    return {}


def _library_entries(directory: Path) -> list[tuple[str, str]]:
    """Recover ``(smiles, name)`` for the compounds a run docked."""
    config = directory / "config.resolved.yaml"
    source: Optional[Path] = None
    if config.exists():
        try:
            import yaml

            data = yaml.safe_load(config.read_text()) or {}
            raw = data.get("ligands")
            if raw:
                # The resolved config may record a relative path, because
                # that is what the user typed. Resolving it against this
                # process's working directory is wrong: the server is
                # started from wherever the user launched the app, which
                # has nothing to do with where the run was produced. That
                # made the ADMET panel work or 404 depending on the
                # launch directory -- the same run, the same data, a
                # different answer. Try the run's own directory and its
                # parent, which is where a library sitting next to the
                # output directory actually lives.
                written = Path(str(raw))
                for candidate in (
                    written,
                    directory / written.name,
                    directory.parent / written.name,
                    directory / written,
                    directory.parent / written,
                ):
                    if candidate.exists() and candidate.is_file():
                        source = candidate
                        break
        except Exception as exc:
            log.debug("could not read resolved config: %s", exc)

    if source is None:
        return []

    entries: list[tuple[str, str]] = []
    suffix = source.suffix.lower()
    if suffix in {".smi", ".smiles", ".txt", ".ism"}:
        for line in source.read_text().splitlines():
            line = line.strip()
            if not line or line.startswith("#"):
                continue
            parts = line.split(None, 1)
            entries.append(
                (parts[0], parts[1].strip() if len(parts) > 1 else parts[0])
            )
    elif suffix in {".sdf", ".mol"}:
        try:
            from rdkit import Chem

            for index, mol in enumerate(Chem.SDMolSupplier(str(source))):
                if mol is None:
                    continue
                name = (
                    mol.GetProp("_Name")
                    if mol.HasProp("_Name")
                    else f"record_{index + 1}"
                )
                entries.append((Chem.MolToSmiles(mol), name))
        except Exception as exc:
            log.debug("could not read SDF library: %s", exc)
    return entries


#: AutoDock atom types that are not element symbols. Vina encodes
#: hydrogen-bonding and aromaticity into the type, so the last columns of a
#: PDBQT are not the element: an aromatic carbon is "A", a hydrogen-bond
#: accepting oxygen is "OA", a polar hydrogen is "HD". Writing those into a
#: PDB's element column gives a viewer nonsense elements, which it then
#: colours and sizes as nonsense.
AUTODOCK_TYPE_TO_ELEMENT = {
    "A": "C",
    "C": "C",
    "NA": "N",
    "NS": "N",
    "N": "N",
    "OA": "O",
    "OS": "O",
    "O": "O",
    "SA": "S",
    "S": "S",
    "HD": "H",
    "H": "H",
    "G0": "C",
    "G1": "C",
    "CG0": "C",
    "CG1": "C",
}


def pdbqt_to_pdb(text: str) -> str:
    """Convert PDBQT text to PDB that a browser viewer can read.

    PDBQT is a PDB with two extra columns -- partial charge and AutoDock
    atom type -- and with the ligand's torsion tree expressed as
    ROOT/BRANCH/TORSDOF records. Truncating each coordinate line at column
    66 drops the extra columns, and the atom type is mapped back to a real
    element symbol rather than discarded, so the viewer colours carbon as
    carbon instead of guessing from the atom name.

    MODEL/ENDMDL records are preserved, so a multi-model output stays
    multi-model.
    """
    out: list[str] = []
    for line in text.splitlines():
        record = line[:6]
        if record in ("ATOM  ", "HETATM"):
            padded = line.ljust(80)
            autodock_type = padded[77:79].strip().upper()
            element = AUTODOCK_TYPE_TO_ELEMENT.get(
                autodock_type,
                # An unmapped two-letter type is usually already an element
                # (metals, halogens): title-case it so "CL" becomes "Cl".
                autodock_type.title() if autodock_type else "",
            )
            out.append(f"{padded[:66]}          {element:>2}")
        else:
            # Match the record name exactly. A prefix test is wrong here and
            # quietly destructive: PDBQT's torsion-tree records ENDROOT and
            # ENDBRANCH both begin with "END", so a prefix match copies them
            # into the PDB, where a parser reading "END" stops at the first
            # one and renders a single atom instead of the ligand.
            #
            # ROOT, BRANCH, ENDBRANCH, ENDROOT, TORSDOF and REMARK are all
            # dropped: they carry no coordinates and PDB has no equivalent.
            name = line.split()[0] if line.split() else ""
            if name in {"MODEL", "ENDMDL", "TER", "END"}:
                out.append(line)
    if not out or not out[-1].startswith("END"):
        out.append("END")
    return "\n".join(out) + "\n"


def _parse_vina_conf(path: Path) -> Optional[dict[str, float]]:
    """Read the grid box back out of the Vina config, for the 3D overlay."""
    if not path.exists():
        return None
    box: dict[str, float] = {}
    for line in path.read_text().splitlines():
        line = line.split("#", 1)[0].strip()
        if "=" not in line:
            continue
        key, _, value = line.partition("=")
        key = key.strip()
        if key in {
            "center_x",
            "center_y",
            "center_z",
            "size_x",
            "size_y",
            "size_z",
        }:
            try:
                box[key] = float(value.strip())
            except ValueError:
                continue
    return box or None


# ---------------------------------------------------------------------------
# Packaging helpers
# ---------------------------------------------------------------------------


def default_workspace() -> Path:
    """Where runs are stored when the user has not chosen somewhere.

    An explicit environment variable wins, then the folder the user picked
    in the app on a previous occasion, then a folder in their home.
    """
    from . import settings as settings_mod

    override = os.environ.get("VINAKIT_WORKSPACE")
    if override:
        return Path(override)
    chosen = settings_mod.stored_workspace()
    if chosen is not None:
        return chosen
    return Path.home() / "vinakit-runs"


def _version() -> str:
    from .. import __version__

    return __version__


def _frontend_dir() -> Optional[Path]:
    """The built UI, when one has been bundled next to this module."""
    candidate = Path(__file__).parent / "static"
    if (candidate / "index.html").exists():
        return candidate
    return None


def _placeholder_page() -> str:
    return (
        "<!doctype html><html><head><meta charset='utf-8'>"
        "<title>vinakit</title>"
        "<style>body{background:#020617;color:#e2e8f0;font:16px/1.6 "
        "ui-sans-serif,system-ui,sans-serif;display:grid;place-items:center;"
        "height:100vh;margin:0}code{background:#0f172a;padding:2px 6px;"
        "border-radius:6px;color:#7dd3fc}div{max-width:38rem;padding:2rem}"
        "h1{font-weight:700;letter-spacing:-0.02em}</style></head><body><div>"
        "<h1>vinakit</h1><p>The API is running, but the user interface has "
        "not been built into this installation.</p>"
        "<p>Build it with <code>npm install &amp;&amp; npm run build</code> "
        "in <code>frontend/</code>, or run the dev server with "
        "<code>npm run dev</code> and open "
        "<code>http://localhost:5173</code>.</p>"
        "<p>The API itself is documented at <code>/api/docs</code>.</p>"
        "</div></body></html>"
    )


def serve(
    workspace: Optional[Path] = None,
    host: str = "127.0.0.1",
    port: int = 8731,
    reload: bool = False,
) -> None:
    """Run the API server."""
    import uvicorn

    # Looking for an update is a preference, and the check reads it; this
    # only sets it going. It is a thread so that an unreachable remote
    # delays nothing, and it runs here rather than in `create_app` so that
    # building the app in a test never touches the network.
    _start_launch_check()

    uvicorn.run(
        create_app(workspace),
        host=host,
        port=port,
        reload=reload,
        log_level="info",
    )

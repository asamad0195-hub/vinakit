"""The built app must not silently fall behind its source.

The browser app is React compiled into a bundle that is committed, so an
installed copy works without Node. That arrangement has one failure mode
and it is silent: edit the UI, forget to build, and the page looks
entirely normal while serving the old code. The only evidence is a file
timestamp nobody has a reason to read.

Node was also installed inside the conda environment rather than on
PATH, so `npm run build` from an ordinary shell said "command not
found" -- and the obvious conclusion, that the machine has no Node, was
wrong. The interpreter running vinakit lives in that same environment,
so the first place to look is beside sys.executable.
"""

import os
import sys
import time
from pathlib import Path

import pytest

from vinakit import webbuild


# --- the bundle this repository ships -------------------------------------


def test_the_committed_bundle_is_current():
    """Fails, rather than warns, when the bundle is behind the source.

    This is the whole point: a warning in a log is what let a stale
    bundle ship in the first place. If this fails, run:

        vinakit build-app
    """
    status = webbuild.bundle_status()
    if status.state == webbuild.NO_SOURCE:
        pytest.skip("installed copy: no frontend/ to be out of date with")
    assert status.ok, (
        f"{status.detail}\n"
        f"newest source: {status.newest_source}\n"
        "Run: vinakit build-app"
    )


# --- finding node ----------------------------------------------------------


def test_node_is_found_even_when_it_is_not_on_path(monkeypatch):
    # The real case: node inside the conda environment, PATH as a
    # Finder-launched app sees it.
    monkeypatch.setenv("PATH", "/usr/bin:/bin:/usr/sbin:/sbin")
    if webbuild.find_node() is None:
        pytest.skip("no node on this machine at all")
    assert webbuild.find_node() is not None


def test_the_environments_own_bin_is_searched_first():
    # vinakit is running from this environment, so a node installed
    # beside this interpreter is the one that belongs to the project.
    assert webbuild._candidate_dirs()[0] == Path(sys.executable).parent


def test_every_candidate_directory_is_absolute():
    assert all(d.is_absolute() for d in webbuild._candidate_dirs())


def test_a_name_that_does_not_exist_is_not_invented(monkeypatch):
    monkeypatch.setenv("PATH", "")
    monkeypatch.setattr(webbuild, "_candidate_dirs", lambda: [])
    assert webbuild.find_executable("definitely-not-installed") is None


def test_a_directory_is_not_mistaken_for_an_executable(tmp_path, monkeypatch):
    (tmp_path / "node").mkdir()
    monkeypatch.setenv("PATH", "")
    monkeypatch.setattr(webbuild, "_candidate_dirs", lambda: [tmp_path])
    assert webbuild.find_node() is None


def test_a_file_that_is_not_executable_is_rejected(tmp_path, monkeypatch):
    target = tmp_path / "node"
    target.write_text("#!/bin/sh\n")
    target.chmod(0o644)
    monkeypatch.setenv("PATH", "")
    monkeypatch.setattr(webbuild, "_candidate_dirs", lambda: [tmp_path])
    assert webbuild.find_node() is None


# --- judging staleness -----------------------------------------------------


def _fake_tree(tmp_path, *, source_age, bundle_age):
    now = time.time()
    source = tmp_path / "frontend"
    (source / "src").mkdir(parents=True)
    (source / "package.json").write_text("{}")
    page = source / "src" / "App.jsx"
    page.write_text("x")
    os.utime(page, (now - source_age, now - source_age))
    os.utime(source / "package.json", (now - source_age, now - source_age))

    bundle = tmp_path / "static"
    (bundle / "assets").mkdir(parents=True)
    built = bundle / "assets" / "index.js"
    built.write_text("y")
    (bundle / "index.html").write_text("<html>")
    for path in (built, bundle / "index.html"):
        os.utime(path, (now - bundle_age, now - bundle_age))
    return source, bundle


def _status(monkeypatch, source, bundle):
    monkeypatch.setattr(webbuild, "source_dir", lambda: source)
    monkeypatch.setattr(webbuild, "bundle_dir", lambda: bundle)
    return webbuild.bundle_status()


def test_a_bundle_newer_than_its_source_is_fresh(tmp_path, monkeypatch):
    source, bundle = _fake_tree(tmp_path, source_age=600, bundle_age=60)
    assert _status(monkeypatch, source, bundle).state == webbuild.FRESH


def test_a_bundle_older_than_its_source_is_stale(tmp_path, monkeypatch):
    source, bundle = _fake_tree(tmp_path, source_age=60, bundle_age=600)
    status = _status(monkeypatch, source, bundle)
    assert status.state == webbuild.STALE
    assert not status.ok


def test_the_stale_report_names_the_file_that_moved(tmp_path, monkeypatch):
    source, bundle = _fake_tree(tmp_path, source_age=60, bundle_age=600)
    status = _status(monkeypatch, source, bundle)
    assert status.newest_source is not None
    assert status.newest_source.name == "App.jsx"


def test_a_dependency_bump_counts_as_a_change(tmp_path, monkeypatch):
    # package-lock changing alters the output without touching a line of
    # our own source, so it has to be part of the comparison.
    source, bundle = _fake_tree(tmp_path, source_age=600, bundle_age=300)
    lock = source / "package-lock.json"
    lock.write_text("{}")
    assert _status(monkeypatch, source, bundle).state == webbuild.STALE


def test_a_missing_bundle_is_reported_as_missing(tmp_path, monkeypatch):
    source, bundle = _fake_tree(tmp_path, source_age=60, bundle_age=600)
    for path in bundle.rglob("*"):
        if path.is_file():
            path.unlink()
    assert _status(monkeypatch, source, bundle).state == webbuild.MISSING


def test_an_installed_copy_has_nothing_to_be_stale_against(monkeypatch):
    # No frontend/ directory: the bundle is all there is, and there is
    # nothing to rebuild it from. That is not a fault.
    monkeypatch.setattr(webbuild, "source_dir", lambda: None)
    status = webbuild.bundle_status()
    assert status.state == webbuild.NO_SOURCE
    assert status.ok
    assert not status.should_report


def test_building_without_sources_says_why(monkeypatch):
    monkeypatch.setattr(webbuild, "source_dir", lambda: None)
    with pytest.raises(webbuild.BuildError, match="installed copy"):
        webbuild.build()


def test_building_without_node_says_where_it_looked(monkeypatch, tmp_path):
    monkeypatch.setattr(webbuild, "source_dir", lambda: tmp_path)
    monkeypatch.setattr(webbuild, "find_npm", lambda: None)
    monkeypatch.setattr(webbuild, "find_node", lambda: None)
    with pytest.raises(webbuild.BuildError, match="conda install"):
        webbuild.build()

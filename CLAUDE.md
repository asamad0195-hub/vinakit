# Working on vinakit

## The browser app is compiled, and the bundle is committed

`frontend/` holds React sources. They are compiled into
`vinakit/app/static/`, and **that bundle is committed**, because an
installed copy of vinakit has to work without Node.

So editing `frontend/src/**` changes nothing that anybody runs until the
bundle is rebuilt. This fails silently and convincingly: the page looks
entirely normal, it just serves the old code. The only direct evidence
is a file timestamp.

**After any change under `frontend/`, run:**

```
vinakit build-app
```

Three things will tell you if you forget — `vinakit doctor`, a warning
when the app server starts, and `validation/test_webbuild.py`, which
fails rather than warns. Do not "fix" that test by rebuilding without
reading what it says; it is reporting a real difference.

## Node lives inside the conda environment

`node` and `npm` are **not on PATH**. They are installed in the project's
conda environment:

```
/Users/abdussamad/miniforge3/envs/vinakit/bin/node
```

A plain `npm run build` from an ordinary shell therefore reports
`command not found`, and the obvious conclusion — that this machine has
no Node — is wrong. `vinakit build-app` finds it (it looks beside
`sys.executable` first, which is the same directory), so prefer that
command over calling npm directly.

The same applies to the Python environment generally: use
`/Users/abdussamad/miniforge3/envs/vinakit/bin/python`, and for conda
itself note that the environment is under `~/miniforge3` while the conda
executable is `/opt/homebrew/Caskroom/miniforge/base/bin/conda` — two
different roots, so `conda install -n vinakit ...` fails and
`conda install -p /Users/abdussamad/miniforge3/envs/vinakit ...` works.

## Standing instructions from the author

- Plan the work, review the plan, then make the change.
- Push to GitHub when a change is done, so other machines can fetch it.
- Do not waste usage credit.
- The MODELLER licence key is personal and the repository is public: the
  mechanism for reading it is committed, the key never is.

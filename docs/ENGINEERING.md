# Engineering workflow

Keep main releasable. Start a short feature branch from current main, make focused commits, and open a pull request even for solo work. Review the diff and merge only after the quality job passes. Keep local environment files and generated coverage data out of Git.

## Developer setup

Use Python 3.12 to match the Docker runtime and CI. From the project root on Windows PowerShell run:

```powershell
py -3.12 -m venv .venv-dev
.\.venv-dev\Scripts\Activate.ps1
python -m pip install -r requirements-dev.txt
python -m pre_commit install
python -m pre_commit run --all-files
python -m pytest --cov=app --cov-report=term-missing
```

On Unix create the environment with python3.12 and activate it with `source .venv-dev/bin/activate`. Activate the environment when committing so the local hooks find the pinned tools. Run `python -m ruff format app tests` to apply formatting. The mypy configuration checks application modules including the bodies of unannotated functions.

## Stage 0 definition of done

The deliverables are the SRS, architecture and decisions, API contract and version policy, Git workflow, installed hooks and push/PR workflow. Verify the pre-commit hooks against all tracked files, verify the test and coverage gate, and check the hosted quality job for the proposed commit. Use the existing gateway as the baseline. Performance and availability measurements belong to service qualification and have distinct acceptance methods in the SRS.

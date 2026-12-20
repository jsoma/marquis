"""Substitute fixture actions without a production code-loading endpoint."""
import os
from pathlib import Path


def fake_action(rt, name, code):
    from marquis import actions

    # Both processes use the same fixture source. Keep the override local to
    # this JobManager and its children, including tests that register engines.
    directory = rt.project_dir / "fixture_modules"
    directory.mkdir(exist_ok=True)
    source = directory / f"{name}.py"
    source.write_text(code)
    sites = [Path(base) / "sitecustomize.py" for base in os.environ.get("PYTHONPATH", "").split(os.pathsep)]
    setup = next((path.read_text() for path in sites if path.exists()), "")
    (directory / "sitecustomize.py").write_text(
        setup + "\n"
        "from pathlib import Path\n"
        "from marquis import actions\n"
        "from types import SimpleNamespace\n"
        "original = actions.builtin\n"
        "def fixture(name):\n"
        "    path = Path(__file__).with_name(name + '.py')\n"
        "    if not path.is_file(): return original(name)\n"
        "    ns = {'__name__': name}\n"
        "    exec(compile(path.read_bytes(), str(path), 'exec'), ns)\n"
        "    return SimpleNamespace(**ns)\n"
        "actions.builtin = fixture\n"
    )
    jobs = rt.jobs
    jobs._env_defaults["PYTHONPATH"] = os.pathsep.join([str(directory), os.environ.get("PYTHONPATH", "")])
    jobs._validate_name = lambda n: n if (directory / f"{n}.py").exists() or n in actions.BUILTINS else type(jobs)._validate_name(jobs, n)

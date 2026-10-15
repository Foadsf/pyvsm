"""Use the requested surfacekit CLI transport when installed; stay portable."""
import importlib.util
import os
from pathlib import Path
import subprocess
from .common import MCUError


def run_cli(args, *, cwd, env, timeout=60):
    # Windows-only canonical fleet path; callers on other hosts may override.
    default = Path("C:/dev/scripts") if os.name == "nt" else Path.home() / "dev/scripts"
    directory = Path(os.environ.get("PYVSM_SURFACE_TOOLS", str(default)))
    source = directory / "surfacekit.py"
    if source.is_file():
        import sys
        module_name = "pyvsm_external_surfacekit"
        module = sys.modules.get(module_name)
        if module is None:
            spec = importlib.util.spec_from_file_location(module_name, source)
            module = importlib.util.module_from_spec(spec)
            sys.modules[module_name] = module
            spec.loader.exec_module(module)
        result = module.run_cli(args, timeout=timeout, cwd=cwd, env=env)
        if result.timed_out or result.start_error:
            raise MCUError(f"surfacekit native launch failed: {result.start_error or 'timeout'}")
        return result.code, result.stdout + result.stderr, "surfacekit.run_cli"
    try:
        result = subprocess.run(args, cwd=cwd, env=env, capture_output=True, text=True,
                                timeout=timeout, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise MCUError(f"native launch failed: {exc}") from exc
    return result.returncode, result.stdout + result.stderr, "stdlib subprocess"

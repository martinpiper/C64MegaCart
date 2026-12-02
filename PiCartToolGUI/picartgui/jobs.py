"""Saved commands ("jobs"): the cartridge type, its options, the slots used and the steps of the command list, under a
name, in jobs.json of the configuration folder. No Qt in here."""
import json
import os
import time
from typing import Dict, List, Optional

from . import hosts as h


def jobs_file() -> str:
    return os.path.join(h.config_dir(), "jobs.json")


def load_all(path: Optional[str] = None) -> Dict[str, dict]:
    try:
        with open(path or jobs_file(), encoding="utf-8") as f:
            return dict(json.load(f))
    except (OSError, ValueError):
        return {}


def _write(jobs: Dict[str, dict], path: Optional[str] = None) -> None:
    path = path or jobs_file()
    with open(path + ".tmp", "w", encoding="utf-8") as f:
        json.dump(jobs, f, indent=2, ensure_ascii=False)
    os.replace(path + ".tmp", path)


def save(name: str, job: dict, path: Optional[str] = None) -> None:
    """job: {"cart": type, "config": options, "slots": [1, 3, 5], "steps": [{"flag", "values", "downloads"} or
    {"raw": [...]}]}"""
    jobs = load_all(path)
    jobs[name] = dict(job, saved=time.strftime("%Y-%m-%d %H:%M"))
    _write(jobs, path)


def delete(name: str, path: Optional[str] = None) -> None:
    jobs = load_all(path)
    jobs.pop(name, None)
    _write(jobs, path)


def names(path: Optional[str] = None) -> List[str]:
    return sorted(load_all(path), key=str.lower)


def script(name: str, command: str, version: str) -> str:
    """A shell script for the Pi that runs the command of a job."""
    return ("#!/bin/bash\n"
            "# %s: a job of the PiCartTool GUI %s, exported %s\n"
            "exec %s \"$@\"\n" % (name, version, time.strftime("%Y-%m-%d"), command))

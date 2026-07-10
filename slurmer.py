#!/usr/bin/env python3
"""
slurmer.py - Interactive SLURM job script generator
"""

import hashlib
import os
import readline
import shutil
import subprocess
from datetime import datetime
from typing import Optional

# ── Path normalisation ────────────────────────────────────────────────────────

_SMB_PREFIX = "/run/user/3966/gvfs/smb-share:server=storage.fht.org,share=imganfac"
_CLEAN_PREFIX = "/facility/imganfac"


def clean_path(path: str) -> str:
    """Replace the verbose SMB mount prefix with the canonical facility path."""
    if path.startswith(_SMB_PREFIX):
        return _CLEAN_PREFIX + path[len(_SMB_PREFIX):]
    return path

# ── Templates ────────────────────────────────────────────────────────────────

CPU_TEMPLATE = """\
#!/bin/bash
#SBATCH --job-name={job_name}\t\t# create a short name for your job
#SBATCH --nodes=1                  \t# node count
#SBATCH --ntasks=1             \t\t# number of tasks across all nodes
#SBATCH --mem={mem}           \t\t# memory per CPU
#SBATCH --partition=cpuq           \t# queue
#SBATCH --error=error_.%j.err\t\t# error log file name
#SBATCH --output=output_%j.log\t\t# output log file name
#SBATCH --time={time}            \t# total run time limit (HH:MM:SS), default is 6 hours
#SBATCH --mail-type=all            \t# send email on job start, end and fail

export PATH=$HOME/miniconda3/bin:$PATH
source $HOME/.bashrc

source activate {env_name} 

python {script_path}
"""

GPU_TEMPLATE = """\
#!/bin/bash
#SBATCH --job-name={job_name}\t\t# create a short name for your job
#SBATCH --nodes=1                  \t# node count
#SBATCH --ntasks=1             \t\t# number of tasks across all nodes
#SBATCH --mem={mem}            \t\t# memory per CPU
#SBATCH --partition=gpuq           \t# queue
#SBATCH --gres=gpu:1              \t# number of GPUs
#SBATCH --error=error_.%j.err\t\t# error log file name
#SBATCH --output=output_%j.log\t\t# output log file name
#SBATCH --time={time}            \t# total run time limit (HH:MM:SS), default is 6 hours
#SBATCH --mail-type=all            \t# send email on job start, end and fail

export PATH=$HOME/miniconda3/bin:$PATH
source $HOME/.bashrc

source activate {env_name}

python {script_path}
"""

# ── Helpers ───────────────────────────────────────────────────────────────────

def prompt(question: str, default: str = "") -> str:
    """Prompt the user and return stripped input, falling back to default."""
    suffix = f" [{default}]" if default else ""
    answer = input(f"  {question}{suffix}: ").strip()
    return answer if answer else default


def _path_completer(text: str, state: int) -> Optional[str]:
    """readline completer that expands filesystem paths."""
    text = os.path.expanduser(text)
    if os.path.isdir(text):
        candidates = [os.path.join(text, f) for f in os.listdir(text)]
    else:
        dirname = os.path.dirname(text) or "."
        prefix  = os.path.basename(text)
        try:
            candidates = [
                os.path.join(dirname, f) if dirname != "." else f
                for f in os.listdir(dirname)
                if f.startswith(prefix)
            ]
        except OSError:
            candidates = []
    # append / to directories so further tab-completion keeps going
    candidates = [c + "/" if os.path.isdir(c) else c for c in sorted(candidates)]
    return candidates[state] if state < len(candidates) else None


def prompt_path(question: str, default: str = "") -> str:
    """Like prompt() but with tab-completion for filesystem paths."""
    readline.set_completer(_path_completer)
    readline.set_completer_delims("\t\n")
    readline.parse_and_bind("tab: complete")
    try:
        return prompt(question, default)
    finally:
        readline.set_completer(None)  # restore default completer


def parse_time(t: str) -> Optional[str]:
    """Parse decimal hours (e.g. 1.5) and return HH:MM:SS, or None if invalid."""
    try:
        hours = float(t)
        if hours <= 0:
            return None
        total_seconds = round(hours * 3600)
        h = total_seconds // 3600
        m = (total_seconds % 3600) // 60
        s = total_seconds % 60
        return f"{h:02d}:{m:02d}:{s:02d}"
    except ValueError:
        return None


def parse_mem(m: str) -> Optional[int]:
    """Parse a memory string and return the value in GB, or None if invalid."""
    m = m.strip().upper()
    if m.endswith("GB"):
        num = m[:-2]
    elif m.endswith("G"):
        num = m[:-1]
    elif m.endswith("MB"):
        num = m[:-2]
        try:
            return round(int(num) / 1024)  # convert MB → GB (rounded)
        except ValueError:
            return None
    elif m.endswith("M"):
        num = m[:-1]
        try:
            return round(int(num) / 1024)
        except ValueError:
            return None
    else:
        num = m  # bare number → GB
    try:
        return int(num)
    except ValueError:
        return None


def ask_mem(default: str) -> str:
    while True:
        raw = prompt("Memory needed in GB (e.g. 64, 128, 256 — max 512)", default)
        gb = parse_mem(raw)
        if gb is None:
            print("  ⚠  Could not parse memory value. Enter a number, e.g. 64 or 64GB.")
        elif gb <= 0:
            print("  ⚠  Memory must be greater than 0.")
        elif gb > 512:
            print(f"  ⚠  {gb}GB exceeds the 512GB maximum.")
        else:
            return f"{gb}GB"


def ask_partition() -> str:
    while True:
        choice = prompt("GPU or CPU job? (gpu/cpu)", "cpu").lower()
        if choice in ("gpu", "g"):
            return "gpu"
        if choice in ("cpu", "c"):
            return "cpu"
        print("  ⚠  Please enter 'gpu' (or 'g') / 'cpu' (or 'c').")


def ask_time() -> str:
    while True:
        t = prompt("Time limit in hours (e.g. 6, 1.5, 0.25)", "6")
        result = parse_time(t)
        if result is not None:
            return result
        print("  ⚠  Please enter a positive number of hours (e.g. 6, 1.5, 0.25).")


def script_sha256(path: str) -> str:
    """Return the SHA-256 hex digest of a file, or a warning string."""
    try:
        h = hashlib.sha256()
        with open(path, "rb") as f:
            for chunk in iter(lambda: f.read(65536), b""):
                h.update(chunk)
        return h.hexdigest()
    except OSError:
        return "(file not found – could not compute hash)"


def write_markdown(
    run_dir: str,
    job_name: str,
    partition: str,
    mem: str,
    time_limit: str,
    env_name: str,
    script_path: str,
    out_file: str,
    now: datetime,
    notes: str = "",
) -> str:
    """Write a human-readable run_info.md into run_dir and return its path."""
    day_str = now.strftime("%A, %d %B %Y")   # e.g. Thursday, 08 May 2026
    time_str = now.strftime("%H:%M")
    script_hash = script_sha256(script_path)
    script_basename = os.path.basename(script_path)
    copied_script_path = os.path.join(run_dir, script_basename)
    sbatch_basename = os.path.basename(out_file)

    # Use clean canonical paths in the markdown
    c_run_dir           = clean_path(run_dir)
    c_sbatch            = clean_path(os.path.join(run_dir, sbatch_basename))
    c_script_path       = clean_path(script_path)
    c_copied_script     = clean_path(copied_script_path)

    gpu_badge = "GPU" if partition == "gpu" else "CPU"

    notes_section = f"\n## Notes\n\n{notes}\n\n---\n" if notes else ""

    md = f"""\
# {job_name}

**{day_str}** at **{time_str}** &nbsp;|&nbsp; {gpu_badge} &nbsp;|&nbsp; `{mem}` RAM &nbsp;|&nbsp; `{time_limit}`

---
{notes_section}
## Job Parameters

| Parameter   | Value |
|-------------|-------|
| Job name    | `{job_name}` |
| Partition   | `{partition}q` |
| Memory      | `{mem}` |
| Time limit  | `{time_limit}` |
| GPU         | {'Yes' if partition == 'gpu' else 'No'} |
| Environment | `{env_name}` |

---

## Paths

**Run folder**
```
{c_run_dir}
```

**Slurm batch script**
```
{c_sbatch}
```

**Original script**
```
{c_script_path}
```

**Copied script**
```
{c_copied_script}
```

**Slurm logs** *(written by Slurm after job submission)*
```
{c_run_dir}/output_<jobid>.log
{c_run_dir}/error_<jobid>.err
```

---

## Script Integrity

| | |
|---|---|
| File | `{script_basename}` |
| SHA-256 | `{script_hash}` |

Verify the copy after the run:
```bash
sha256sum {c_copied_script}
```

---

## Reproducing This Run

**1. Activate the environment**
```bash
source $HOME/.bashrc
source activate {env_name}
```

**2. Run the script directly**
```bash
python {c_script_path}
```

**3. Re-submit to Slurm**
```bash
sbatch {c_sbatch}
```

---

*Generated by slurmer · {now.strftime("%Y-%m-%d %H:%M:%S")}*
"""

    md_path = os.path.join(run_dir, "run_info.md")
    with open(md_path, "w") as fh:
        fh.write(md)
    return md_path


def update_job_log(
    job_name: str,
    script_path: str,
    partition: str,
    run_dir: str,
    now: datetime,
    notes: str = "",
) -> None:
    """Append a row to the global jobs.md log."""
    log_real = "/run/user/3966/gvfs/smb-share:server=storage.fht.org,share=imganfac/Damian/slurmer_markdown/jobs.md"
    log_display = "/facility/imganfac/Damian/slurmer_markdown/jobs.md"

    os.makedirs(os.path.dirname(log_real), exist_ok=True)

    header = (
        "| Date & Time | Job Name | Script | Type | Run Info | Notes |\n"
        "|-------------|----------|--------|------|----------|-------|\n"
    )

    date_str  = now.strftime("%Y-%m-%d %H:%M")
    script_bn = clean_path(script_path)
    job_type  = partition.upper()
    log_dir   = os.path.dirname(log_real)
    rel_path  = os.path.relpath(os.path.join(run_dir, "run_info.md"), log_dir)
    info_link = f"[run_info.md]({rel_path})"
    safe_notes = notes.replace("|", "\\|").replace("\n", " ").strip()
    row = f"| {date_str} | `{job_name}` | `{script_bn}` | {job_type} | {info_link} | {safe_notes} |\n"

    if os.path.isfile(log_real):
        with open(log_real, "r") as fh:
            existing = fh.read()
        # Insert the new row immediately after the header separator line
        insert_after = header.rstrip("\n").split("\n")[-1] + "\n"
        insertion_point = existing.find(insert_after)
        if insertion_point != -1:
            insertion_point += len(insert_after)
            updated = existing[:insertion_point] + row + existing[insertion_point:]
        else:
            updated = existing + row  # fallback: append
        with open(log_real, "w") as fh:
            fh.write(updated)
    else:
        with open(log_real, "w") as fh:
            fh.write("# Job Log\n\n")
            fh.write(header)
            fh.write(row)


def export_conda_env(env_name: str, run_dir: str) -> tuple:
    """Export the conda environment YAML to run_dir/environment.yml.
    Returns (out_path, status_message)."""
    out_path = os.path.join(run_dir, "environment.yml")
    try:
        result = subprocess.run(
            ["conda", "env", "export", "-n", env_name],
            capture_output=True,
            text=True,
        )
        if result.returncode == 0:
            with open(out_path, "w") as fh:
                fh.write(result.stdout)
            return out_path, f"    Conda env  : environment.yml"
        else:
            msg = result.stderr.strip().splitlines()[0] if result.stderr.strip() else "unknown error"
            return "", f"    ⚠  Could not export conda env '{env_name}': {msg}"
    except FileNotFoundError:
        return "", "    ⚠  'conda' not found on PATH – environment not exported."


# ── Main ──────────────────────────────────────────────────────────────────────

def main():
    logo = r"""
        ___
     .-'   '-.
    /  o   o  \    S L U R M E R
   |     w     |   submit. track. reproduce.
    \  '---'  /    ~~~~~~~~~~~~~~~~~~~~~~~~~~
    /\/\/\/\/\/\
   | |  | |  | |
   |_|  |_|  |_|
"""
    print(logo)
    print("╔══════════════════════════════════════╗")
    print("║        slurmer  –  job builder       ║")
    print("╚══════════════════════════════════════╝\n")

    # 1 – Job name
    job_name = prompt("Job name", "my_job")

    # 2 – Partition
    partition = ask_partition()

    # 3 – Memory
    default_mem = "64G" if partition == "cpu" else "64G"
    mem = ask_mem(default_mem)

    # 4 – Time
    time_limit = ask_time()

    # 5 – Conda environment
    env_name = prompt("Conda environment name", "nobias")

    # 6 – Script path
    script_path = prompt_path("Full path to Python script",
                              "/path/to/your/script.py")

    # 7 – Notes
    notes = prompt("Notes (optional, press Enter to skip)", "")

    # ── Create timestamped run folder ─────────────────────────────────────────
    now = datetime.now()
    timestamp = now.strftime("%Y-%m-%d--%H-%M")
    safe_name = job_name.replace(" ", "_")
    base_dir = os.path.dirname(os.path.abspath(__file__))
    date_str = now.strftime("%Y-%m-%d")
    runs_dir = os.path.join(base_dir, "slurm_runs", date_str)
    run_dir = os.path.join(runs_dir, f"{safe_name}_{partition}_{timestamp}")
    os.makedirs(run_dir, exist_ok=True)

    # ── Build the script ──────────────────────────────────────────────────────
    template = GPU_TEMPLATE if partition == "gpu" else CPU_TEMPLATE
    content = template.format(
        job_name=job_name,
        mem=mem,
        time=time_limit,
        env_name=env_name,
        script_path=clean_path(script_path),
        run_dir=clean_path(run_dir),
    )

    # ── Write sbatch file into run folder ────────────────────────────────────
    out_file = os.path.join(run_dir, "script.sbatch")

    with open(out_file, "w") as fh:
        fh.write(content)

    # ── Copy the Python script into the run folder ────────────────────────────
    if os.path.isfile(script_path):
        copied_script = os.path.join(run_dir, os.path.basename(script_path))
        shutil.copyfile(script_path, copied_script)
        script_copy_msg = f"    Script copy: {os.path.basename(script_path)}"
    else:
        script_copy_msg = f"    ⚠  Script not found at '{script_path}', could not copy."

    # ── Export conda environment ──────────────────────────────────────────────
    _, conda_msg = export_conda_env(env_name, run_dir)

    # ── Write markdown run info ───────────────────────────────────────────────
    md_path = write_markdown(
        run_dir=run_dir,
        job_name=job_name,
        partition=partition,
        mem=mem,
        time_limit=time_limit,
        env_name=env_name,
        script_path=script_path,
        out_file=out_file,
        now=now,
        notes=notes,
    )

    # ── Update global job log ─────────────────────────────────────────────────
    update_job_log(
        job_name=job_name,
        script_path=script_path,
        partition=partition,
        run_dir=run_dir,
        now=now,
        notes=notes,
    )

    print(f"\n✅  Run folder created:\n    {run_dir}")
    print(f"    Batch file : {os.path.basename(out_file)}")
    print(script_copy_msg)
    print(conda_msg)
    print(f"    Run info   : run_info.md")
    print("\n── Preview ─────────────────────────────────────────────────────────\n")
    print(content)
    print("────────────────────────────────────────────────────────────────────")
    print(f"\nTo submit:  sbatch {clean_path(out_file)}\n")


if __name__ == "__main__":
    main()

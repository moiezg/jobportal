"""Move your data between machines: `python -m app.userdata export FILE` / `import FILE [--merge]`.

Exports what you created (My profile and its draft, tailoring preferences, job rules incl. company
boards, master resume, tracker, tailored resumes, cover letters, group resumes) plus the jobs those
rows point at, so they can be re-linked on the other machine. Never exports AI keys or provider
settings, SECRET_KEY or APP_PASSWORD: set those up again on the new machine.
"""
from __future__ import annotations

import json
import sys

from . import db
from .config import get_settings
from .models import Job

FORMAT = "jobportal-userdata"
VERSION = 1
SETTING_KEYS = ("candidate_profile", "candidate_profile_draft", "tailoring_prefs", "profile", "master_resume")
JOB_FIELDS = ("source", "external_id", "title", "company", "url", "location", "countries", "work_mode",
              "remote_scope", "description", "posted_at", "sponsorship", "sponsorship_evidence", "match",
              "match_reason")


class UserDataError(Exception):
    """User-presentable failure."""


def _job_identity(row) -> dict:
    return {f: row[f] for f in JOB_FIELDS}


def export_data(conn) -> dict:
    settings = {k: db.get_setting(conn, k) for k in SETTING_KEYS if db.get_setting(conn, k) is not None}
    jobs: dict[int, dict] = {}

    def ref(job_id: int):
        if job_id not in jobs:
            row = conn.execute("SELECT * FROM jobs WHERE id=?", (job_id,)).fetchone()
            if row is None:
                return None
            jobs[job_id] = _job_identity(row)
        return f"{jobs[job_id]['source']}:{jobs[job_id]['external_id']}"

    applications = [{"job": ref(r["job_id"]), "status": r["status"], "notes": r["notes"],
                     "applied_on": r["applied_on"], "updated_at": r["updated_at"]}
                    for r in conn.execute("SELECT * FROM applications ORDER BY id")]
    tailored = [{"job": ref(r["job_id"]), "created_at": r["created_at"], "resume": json.loads(r["resume_json"]),
                 "notes": json.loads(r["notes_json"]), "model": r["model"], "input_tokens": r["input_tokens"],
                 "output_tokens": r["output_tokens"]}
                for r in conn.execute("SELECT * FROM tailored ORDER BY id")]
    letters = [{"job": ref(r["job_id"]), "created_at": r["created_at"], "letter": json.loads(r["letter_json"]),
                "notes": json.loads(r["notes_json"]), "model": r["model"], "input_tokens": r["input_tokens"],
                "output_tokens": r["output_tokens"]}
               for r in conn.execute("SELECT * FROM cover_letters ORDER BY id")]
    groups = [{"group_key": r["group_key"], "group_name": r["group_name"],
               "jobs": [j for j in (ref(i) for i in json.loads(r["job_ids_json"])) if j],
               "created_at": r["created_at"], "resume": json.loads(r["resume_json"]),
               "notes": json.loads(r["notes_json"]), "model": r["model"], "input_tokens": r["input_tokens"],
               "output_tokens": r["output_tokens"]}
              for r in conn.execute("SELECT * FROM group_resumes ORDER BY id")]
    return {"format": FORMAT, "version": VERSION, "exported_at": db.now_iso(), "settings": settings,
            "jobs": list(jobs.values()),
            "applications": [a for a in applications if a["job"]],
            "tailored": [t for t in tailored if t["job"]],
            "cover_letters": [c for c in letters if c["job"]],
            "group_resumes": groups}


def _is_empty(conn) -> bool:
    if db.get_setting(conn, "candidate_profile"):
        return False
    return not any(conn.execute(f"SELECT 1 FROM {t} LIMIT 1").fetchone()
                   for t in ("applications", "tailored", "cover_letters", "group_resumes"))


def import_data(conn, data: dict, merge: bool = False) -> dict:
    if not isinstance(data, dict) or data.get("format") != FORMAT:
        raise UserDataError("Not a job portal export file.")
    if data.get("version") != VERSION:
        raise UserDataError(f"Unsupported export version {data.get('version')!r} (this app reads {VERSION}).")
    if not merge and not _is_empty(conn):
        raise UserDataError("This database already has a profile or saved work. Use --merge to add to it.")

    for key, value in (data.get("settings") or {}).items():
        if key not in SETTING_KEYS:
            continue                                   # never import anything else (e.g. provider keys)
        if merge and db.get_setting(conn, key) is not None:
            continue
        db.set_setting(conn, key, value)

    ids: dict[str, int] = {}
    for j in data.get("jobs") or []:
        ident = f"{j['source']}:{j['external_id']}"
        row = conn.execute("SELECT id FROM jobs WHERE source=? AND external_id=?",
                           (j["source"], j["external_id"])).fetchone()
        if row is None:
            db.save_job(conn, Job(**{f: j.get(f) for f in JOB_FIELDS if j.get(f) is not None}))
            row = conn.execute("SELECT id FROM jobs WHERE source=? AND external_id=?",
                               (j["source"], j["external_id"])).fetchone()
        ids[ident] = row["id"]

    counts = {"applications": 0, "tailored": 0, "cover_letters": 0, "group_resumes": 0}
    for a in data.get("applications") or []:
        if a.get("job") in ids:
            cur = conn.execute("INSERT OR IGNORE INTO applications(job_id, status, notes, applied_on, updated_at) "
                               "VALUES(?,?,?,?,?)", (ids[a["job"]], a.get("status") or "saved", a.get("notes") or "",
                                                     a.get("applied_on"), a.get("updated_at") or db.now_iso()))
            counts["applications"] += cur.rowcount
    for table, body in (("tailored", "resume"), ("cover_letters", "letter")):
        col = "resume_json" if table == "tailored" else "letter_json"
        for t in data.get(table) or []:
            if t.get("job") not in ids:
                continue
            job_id = ids[t["job"]]
            if conn.execute(f"SELECT 1 FROM {table} WHERE job_id=? AND created_at=?",
                            (job_id, t.get("created_at"))).fetchone():
                continue                               # already imported (merge)
            conn.execute(f"INSERT INTO {table}(job_id, created_at, {col}, notes_json, model, input_tokens, "
                         "output_tokens) VALUES(?,?,?,?,?,?,?)",
                         (job_id, t.get("created_at") or db.now_iso(), json.dumps(t.get(body) or {}),
                          json.dumps(t.get("notes") or {}), t.get("model") or "", int(t.get("input_tokens") or 0),
                          int(t.get("output_tokens") or 0)))
            counts[table] += 1
    for g in data.get("group_resumes") or []:
        if conn.execute("SELECT 1 FROM group_resumes WHERE group_key=? AND created_at=?",
                        (g.get("group_key"), g.get("created_at"))).fetchone():
            continue
        job_ids = [ids[j] for j in g.get("jobs") or [] if j in ids]
        conn.execute("INSERT INTO group_resumes(group_key, group_name, job_ids_json, created_at, resume_json, "
                     "notes_json, model, input_tokens, output_tokens) VALUES(?,?,?,?,?,?,?,?,?)",
                     (g.get("group_key") or "", g.get("group_name") or "", json.dumps(job_ids),
                      g.get("created_at") or db.now_iso(), json.dumps(g.get("resume") or {}),
                      json.dumps(g.get("notes") or {}), g.get("model") or "", int(g.get("input_tokens") or 0),
                      int(g.get("output_tokens") or 0)))
        counts["group_resumes"] += 1
    counts["jobs"] = len(ids)
    return counts


def main(argv: list[str]) -> int:
    if len(argv) < 2 or argv[0] not in ("export", "import"):
        print("usage: python -m app.userdata export FILE.json | import FILE.json [--merge]", file=sys.stderr)
        return 2
    settings = get_settings()
    db.init_db(settings)
    command, path = argv[0], argv[1]
    try:
        with db.session(settings) as conn:
            if command == "export":
                data = export_data(conn)
                with open(path, "w", encoding="utf-8") as fh:
                    json.dump(data, fh, ensure_ascii=False, indent=1)
                print(f"Exported to {path}: {len(data['applications'])} tracked, {len(data['tailored'])} tailored, "
                      f"{len(data['cover_letters'])} cover letters, {len(data['group_resumes'])} group resumes. "
                      "AI keys are not included: add them again on the new machine.")
            else:
                with open(path, encoding="utf-8") as fh:
                    counts = import_data(conn, json.load(fh), merge="--merge" in argv[2:])
                print("Imported: " + ", ".join(f"{v} {k}" for k, v in counts.items()))
    except (UserDataError, OSError, json.JSONDecodeError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))

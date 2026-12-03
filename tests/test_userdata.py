import json
import re
from dataclasses import replace

import pytest

from app import candidate, db, userdata
from app.models import Profile

from .test_app import seed
from .test_candidate import PROFILE_FORM


def fill(settings):
    seed(settings)
    with db.session(settings) as conn:
        db.set_setting(conn, candidate.PROFILE_KEY, candidate.profile_from_form(PROFILE_FORM))
        db.set_setting(conn, candidate.PREFS_KEY, {"facts": "Notice period: 30 days"})
        db.save_profile(conn, Profile(ats_boards=["greenhouse:gitlab"]))
        db.set_setting(conn, "master_resume", "Old resume")
        db.set_setting(conn, "ai_providers", {"providers": {"groq": {"keys": "sealed-secret"}}})
        conn.execute("INSERT INTO applications(job_id, status, updated_at) VALUES(1, 'applied', '2026-12-01')")
        conn.execute("INSERT INTO tailored(job_id, created_at, resume_json, notes_json, model) "
                     "VALUES(1, '2026-12-02', ?, '{}', 'Local engine (no AI)')", (json.dumps({"name": "Asha"}),))
        conn.execute("INSERT INTO group_resumes(group_key, group_name, job_ids_json, created_at, resume_json, "
                     "notes_json, model) VALUES('java-india', 'Java', '[1, 3]', '2026-12-02', '{}', '{}', 'x')")


def test_round_trip_into_a_fresh_database(settings, tmp_path):
    fill(settings)
    with db.session(settings) as conn:
        data = userdata.export_data(conn)
    raw = json.dumps(data)
    assert "ai_providers" not in raw and "sealed-secret" not in raw
    assert not re.search(r"sk-[A-Za-z0-9]{20,}|AIza|gsk_", raw)
    assert settings.secret_key not in raw and settings.app_password not in raw

    fresh = replace(settings, data_dir=str(tmp_path / "other"))
    db.init_db(fresh)
    with db.session(fresh) as conn:
        counts = userdata.import_data(conn, json.loads(raw))
        assert counts["applications"] == 1 and counts["tailored"] == 1 and counts["group_resumes"] == 1
        assert candidate.load_profile(conn)["experience"][0]["company"] == "PayCo"
        assert candidate.load_prefs(conn)["facts"] == "Notice period: 30 days"
        assert db.load_profile(conn).ats_boards == ["greenhouse:gitlab"]
        assert db.get_setting(conn, "ai_providers") is None
        job = conn.execute("SELECT j.title FROM applications a JOIN jobs j ON j.id = a.job_id").fetchone()
        assert job["title"] == "Senior Backend Engineer"
        ids = json.loads(conn.execute("SELECT job_ids_json FROM group_resumes").fetchone()[0])
        assert len(ids) == 2
        with pytest.raises(userdata.UserDataError, match="--merge"):
            userdata.import_data(conn, json.loads(raw))
        again = userdata.import_data(conn, json.loads(raw), merge=True)
        assert again["tailored"] == 0 and again["applications"] == 0          # nothing duplicated


def test_unknown_version_and_foreign_files_refused(settings):
    db.init_db(settings)
    with db.session(settings) as conn:
        with pytest.raises(userdata.UserDataError, match="version"):
            userdata.import_data(conn, {"format": userdata.FORMAT, "version": 99})
        with pytest.raises(userdata.UserDataError, match="Not a job portal"):
            userdata.import_data(conn, {"hello": "world"})


def test_cli(settings, tmp_path, capsys):
    fill(settings)
    out = tmp_path / "userdata-x.json"
    assert userdata.main(["export", str(out)]) == 0 and out.exists()
    assert "AI keys are not included" in capsys.readouterr().out
    assert userdata.main(["bogus"]) == 2

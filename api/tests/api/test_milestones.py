"""P12: Milestones are editable. A Rock's status is computed from its Milestones, so a Milestone edit and Make it an
Issue from that Rock both lock the Rock row first, and each Milestone carries a version (lost-update protection)."""
import threading

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import delete, select, text
from sqlalchemy.orm import sessionmaker

from app.api.deps import get_db
from app.db import models as m
from app.main import app
from app.rules.clock import FrozenClock

from .conftest import NOW


def rock(client, rock_id):
    return next(r for r in client.get("/teams/team_lead/rocks").json() if r["id"] == rock_id)


def milestone(client, rock_id, ms_id):
    return next(x for x in rock(client, rock_id)["milestones"] if x["id"] == ms_id)


class TestEditing:
    def test_marking_the_past_due_milestone_done_puts_the_rock_back_on_track(self, as_user):
        c = as_user("u3")
        assert rock(c, "r2")["status"] == "off_track"  # ms5 is past due
        r = c.patch("/milestones/ms5", json={"done": True, "expected_version": 1})
        assert r.status_code == 200, r.text
        assert (r.json()["done"], r.json()["version"]) == (True, 2)
        assert rock(c, "r2")["status"] == "on_track"
        assert rock(c, "r2")["progress_percent"] == 25  # 2 of 8 done

    def test_title_and_due_date(self, as_user):
        c = as_user("u3")
        r = c.patch("/milestones/ms5", json={"title": "Shortlist of 3", "due_date": "2026-11-30"})
        assert r.status_code == 200, r.text
        got = milestone(c, "r2", "ms5")
        assert (got["title"], got["due_date"], got["past_due"]) == ("Shortlist of 3", "2026-11-30", False)
        assert rock(c, "r2")["status"] == "on_track"  # moving the due date also moves the Rock's status

    def test_stale_version_is_409_with_what_is_stored(self, as_user):
        c = as_user("u3")
        assert c.patch("/milestones/ms5", json={"done": True, "expected_version": 1}).status_code == 200
        r = as_user("u2").patch("/milestones/ms5", json={"title": "Other", "expected_version": 1})
        assert r.status_code == 409
        body = r.json()["error"]
        assert body["code"] == "stale_write"
        assert body["current"] == {"title": "Shortlist of 5", "due_date": "2026-11-10", "done": True, "version": 2}
        assert milestone(c, "r2", "ms5")["title"] == "Shortlist of 5"

    def test_the_same_values_again_write_nothing(self, as_user, session):
        floor = session.scalar(select(m.AuditEvent.id).order_by(m.AuditEvent.id.desc()).limit(1)) or 0
        c = as_user("u3")
        r = c.patch("/milestones/ms5", json={"done": False, "title": "Shortlist of 5", "expected_version": 1})
        assert (r.status_code, r.json()["version"]) == (200, 1)
        session.expire_all()
        assert session.get(m.Milestone, "ms5").updated_at is None and session.get(m.Rock, "r2").updated_at is None
        assert session.scalars(select(m.AuditEvent).where(m.AuditEvent.id > floor)).all() == []

    def test_the_same_values_on_a_stale_version_are_still_409(self, as_user):
        c = as_user("u3")
        assert c.patch("/milestones/ms5", json={"title": "Renamed"}).status_code == 200  # now version 2
        r = c.patch("/milestones/ms5", json={"title": "Renamed", "expected_version": 1})
        assert (r.status_code, r.json()["error"]["code"]) == (409, "stale_write")

    def test_another_quarters_milestones_are_409(self, as_user):
        from datetime import timedelta

        app.state.clock = FrozenClock(NOW + timedelta(days=60))  # 2027-Q1: the Rocks list no longer shows r2
        r = as_user("u3").patch("/milestones/ms5", json={"done": True})
        assert (r.status_code, r.json()["error"]["code"]) == (409, "not_current_quarter")

    @pytest.mark.parametrize("body", [{}, {"title": "  "}, {"done": None}, {"rock_id": "r1"}, {"done": "yes"},
                                      {"due_date": 0}, {"due_date": "2026-11-10T00:00:00"}, {"done": True, "expected_version": 0}])
    def test_bad_bodies_are_422(self, as_user, body):
        assert as_user("u3").patch("/milestones/ms5", json=body).status_code == 422

    def test_observer_403_outsider_and_missing_404(self, as_user):
        assert as_user("u5").patch("/milestones/ms5", json={"done": True}).status_code == 403
        outsider = as_user("u3").patch("/milestones/ms12", json={"done": True})  # r6 is a Sales Rock
        missing = as_user("u3").patch("/milestones/nope", json={"done": True})
        assert outsider.status_code == missing.status_code == 404
        assert outsider.json() == missing.json()  # an existing record elsewhere looks missing

    def test_admin_edits_any_team(self, as_user):
        assert as_user("u1").patch("/milestones/ms12", json={"done": True}).status_code == 200


class TestAudit:
    def test_an_edit_records_before_and_after(self, as_user, session):
        floor = session.scalar(select(m.AuditEvent.id).order_by(m.AuditEvent.id.desc()).limit(1)) or 0
        as_user("u3").patch("/milestones/ms5", json={"done": True, "title": "Shortlist of 3"})
        session.expire_all()
        [e] = session.scalars(select(m.AuditEvent).where(m.AuditEvent.id > floor)).all()
        assert (e.action, e.entity_type, e.entity_id, e.entity_label, e.actor_id, e.team_id) == (
            "milestone.updated", "milestone", "ms5", "Shortlist of 5", "u3", "team_lead")
        assert e.changes == {"done": [False, True], "title": ["Shortlist of 5", "Shortlist of 3"]}


# ---------- races: these commit, so they run on their own connections ----------

@pytest.fixture
def real_db(committed_engine):
    """Committed requests on their own connections. Teardown restores ms5/r2, but their audit events stay (the
    trail is append-only): tests that read events filter by id floor or take the latest, never count them."""
    factory = sessionmaker(committed_engine, expire_on_commit=False)

    def per_request():
        with factory() as s:
            yield s

    app.dependency_overrides[get_db] = per_request
    original = app.state.clock
    app.state.clock = FrozenClock(NOW)
    yield committed_engine
    app.state.clock = original
    app.dependency_overrides.clear()
    with committed_engine.begin() as conn:
        conn.execute(delete(m.Issue).where(m.Issue.id.like("i\\_%")))
        conn.execute(text("UPDATE milestones SET done = false, title = 'Shortlist of 5', due_date = '2026-11-10', "
                          "version = 1, updated_at = NULL WHERE id = 'ms5'"))
        conn.execute(text("UPDATE rocks SET updated_at = NULL WHERE id = 'r2'"))  # or the clock would resume after it


def _queued_behind(real_db, competing_sql, request):
    """Run `request` while another transaction holds `competing_sql` uncommitted; prove the request waits on it."""
    from tests.conftest import wait_until_blocked_by

    result = {}
    with TestClient(app) as c:
        c.post("/auth/login", json={"user_id": "u3"})
        with real_db.connect() as other:
            tx = other.begin()
            pid = other.execute(text("SELECT pg_backend_pid()")).scalar()
            for sql in competing_sql:
                other.execute(text(sql))
            t = threading.Thread(target=lambda: result.update(r=request(c)))
            t.start()
            wait_until_blocked_by(real_db, pid)
            tx.commit()
        t.join(10)
    return result["r"]


def test_milestone_done_meanwhile_means_the_rock_is_not_made_an_issue(real_db):
    """What a concurrent Milestone edit does: lock the Rock, then change the Milestone. Make it an Issue must wait on
    the Rock and judge the committed Milestones; without its Rock lock it would see ms5 past due and raise one."""
    r = _queued_behind(real_db, ["SELECT id FROM rocks WHERE id = 'r2' FOR NO KEY UPDATE",
                                 "UPDATE milestones SET done = true, version = 2 WHERE id = 'ms5'"],
                       lambda c: c.post("/rocks/r2/issue"))
    assert (r.status_code, r.json()["error"]["code"]) == (409, "not_off_track")


def test_an_edit_queued_behind_another_reads_its_result(real_db):
    """Another edit holds the Rock and sets ms5 done. Ours (done = false) must wait for the Rock BEFORE reading:
    reading first, it would see done = false, call it a no-op and silently keep the other edit's true."""
    from app.db import models as mm

    r = _queued_behind(real_db, ["SELECT id FROM rocks WHERE id = 'r2' FOR NO KEY UPDATE",
                                 "UPDATE milestones SET done = true, version = 2 WHERE id = 'ms5'"],
                       lambda c: c.patch("/milestones/ms5", json={"done": False}))
    assert (r.status_code, r.json()["done"], r.json()["version"]) == (200, False, 3), r.text
    with real_db.connect() as conn:
        changes = conn.execute(select(mm.AuditEvent.changes).where(mm.AuditEvent.entity_id == "ms5")
                               .order_by(mm.AuditEvent.id.desc()).limit(1)).scalar()
    assert changes == {"done": [True, False]}  # the real before


def test_concurrent_saves_on_one_version_exactly_one_wins(real_db):
    users = ["u1", "u2", "u3", "u4"] * 2
    barrier, out, lock = threading.Barrier(len(users)), [], threading.Lock()

    def save(i, u):
        with TestClient(app) as c:
            c.post("/auth/login", json={"user_id": u})
            barrier.wait()
            r = c.patch("/milestones/ms5", json={"title": f"Shortlist {i}", "expected_version": 1})
            with lock:
                out.append(r.status_code)

    ts = [threading.Thread(target=save, args=(i, u)) for i, u in enumerate(users)]
    [t.start() for t in ts]
    [t.join(30) for t in ts]
    assert sorted(out) == [200] + [409] * (len(users) - 1), out
    with real_db.connect() as conn:
        assert conn.execute(text("SELECT version FROM milestones WHERE id = 'ms5'")).scalar() == 2

"""Rocks (seeded): current quarter, with computed status and progress. Milestones are editable (P12)."""
from datetime import datetime

from fastapi import APIRouter, Depends, Response, status
from sqlalchemy import select, update
from sqlalchemy.orm import Session

from ...db import models as m
from ...db.load import milestone_of, rock_of
from ...rules import engine
from ...rules.weeks import local_date, quarter_of
from ...audit import record
from ...realtime import publish
from ..deps import CurrentUser, current_user, get_db, load_in_team, now, team_reader
from ..errors import AppError, conflict, not_found
from ..raise_issue import lock, raise_or_return, rock_source
from ..schemas import IdPath, IssueOut, MilestoneOut, MilestonePatch, PersonRef, RockOut
from .issues import issues_out

router = APIRouter(tags=["rocks"])


@router.get("/teams/{team_id}/rocks", response_model=list[RockOut],
            summary="Current quarter's Rocks with owner, computed status, progress and Milestones")
def list_rocks(team: m.Team = Depends(team_reader), db: Session = Depends(get_db), at: datetime = Depends(now)):
    today = local_date(at)
    rocks = db.scalars(select(m.Rock).where(m.Rock.team_id == team.id, m.Rock.quarter == quarter_of(today)).order_by(m.Rock.id)).all()
    milestones = db.scalars(select(m.Milestone).where(m.Milestone.rock_id.in_([r.id for r in rocks]))
                            .order_by(m.Milestone.due_date, m.Milestone.id)).all()
    owners = {u.id: u.name for u in db.scalars(select(m.User).where(m.User.id.in_({r.owner_id for r in rocks})))}
    raised = {i.source_rock_id: i.id for i in db.scalars(select(m.Issue).where(
        m.Issue.source_rock_id.in_([r.id for r in rocks]), m.open_as_of(at)))} if rocks else {}
    out = []
    for r in rocks:
        ms = [x for x in milestones if x.rock_id == r.id]
        plain = [milestone_of(x) for x in ms]
        out.append(RockOut(
            id=r.id, title=r.title, owner=PersonRef(id=r.owner_id, name=owners[r.owner_id]), quarter=r.quarter,
            status=engine.rock_status(rock_of(r), plain, at), progress_percent=engine.rock_progress(rock_of(r), plain),
            milestones=[MilestoneOut(id=x.id, version=x.version, title=x.title, due_date=x.due_date, done=x.done,
                                     past_due=not x.done and x.due_date < today) for x in ms],
            open_issue_id=raised.get(r.id),
        ))
    return out


@router.post("/rocks/{rock_id}/issue", response_model=IssueOut, status_code=status.HTTP_201_CREATED,
             summary="Bonus — Make it an Issue from an off-track Rock, or return its existing unsolved Issue (200)",
             responses={200: {"description": "An unsolved Issue already existed for this Rock; it is returned"},
                        409: {"description": "The Rock is not off track"}})
def issue_from_rock(response: Response, rock_id: IdPath, user: CurrentUser = Depends(current_user),
                    db: Session = Depends(get_db), at: datetime = Depends(now)):
    rock = load_in_team(db, m.Rock, rock_id, user, write=True, what="rock")
    lock_rock(db, rock.id)  # a Milestone edit committing now could change the status judged below (P12)

    def off_track() -> None:
        if rock.quarter != quarter_of(local_date(at)):  # same scope as the Rocks list: this quarter only
            raise conflict("not_current_quarter", "only this quarter's Rocks can be made an Issue")
        milestones = [milestone_of(x) for x in db.scalars(select(m.Milestone).where(m.Milestone.rock_id == rock.id))]
        if engine.rock_status(rock_of(rock), milestones, at) != "off_track":
            raise conflict("not_off_track", "only an off-track Rock can be made an Issue")

    issue, created = raise_or_return(db, rock_source(rock), title=f"Rock off track: {rock.title}",
                                     owner_id=user.id, at=at, check_eligible=off_track)
    if not created:
        response.status_code = status.HTTP_200_OK
    return issues_out(db, [issue])[0]


# ---------- editing Milestones (P12) ----------

def lock_rock(db: Session, rock_id: str) -> m.Rock:
    """A Rock's status is computed from its Milestones, so every write that depends on it (a Milestone edit, Make it
    an Issue) takes this lock first: they run one at a time, and each reads the Milestones as committed."""
    return lock(db, m.Rock, m.Rock.id == rock_id)


def _milestone_out(x: m.Milestone, at: datetime) -> MilestoneOut:
    return MilestoneOut(id=x.id, version=x.version, title=x.title, due_date=x.due_date, done=x.done,
                        past_due=not x.done and x.due_date < local_date(at))


@router.patch("/milestones/{milestone_id}", response_model=MilestoneOut,
              summary="Edit a Milestone (done, title, due date); its Rock's status follows",
              responses={409: {"description": "stale_write: someone changed this Milestone after you loaded it"}})
def edit_milestone(milestone_id: IdPath, body: MilestonePatch, user: CurrentUser = Depends(current_user),
                   db: Session = Depends(get_db), at: datetime = Depends(now)):
    ms = db.get(m.Milestone, milestone_id)
    if ms is None:
        raise not_found("milestone")
    load_in_team(db, m.Rock, ms.rock_id, user, write=True, what="milestone")  # the Rock's team decides; same 404
    rock = lock_rock(db, ms.rock_id)
    if rock.quarter != quarter_of(local_date(at)):  # same scope as the Rocks list and Make it an Issue
        raise conflict("not_current_quarter", "only this quarter's Milestones can be edited")
    ms = db.get(m.Milestone, milestone_id, populate_existing=True)  # as committed, now that the Rock is ours
    wanted = {k: v for k, v in body.model_dump(include={"done", "title", "due_date"}).items() if v is not None}
    changes = {k: [getattr(ms, k), v] for k, v in wanted.items() if getattr(ms, k) != v}
    label, seen = ms.title, {"title": ms.title, "due_date": ms.due_date.isoformat(), "done": ms.done, "version": ms.version}
    if not changes and body.expected_version in (None, ms.version):
        db.rollback()  # the same values again: no write, no version bump, no event, no hint
        return _milestone_out(ms, at)
    stmt = update(m.Milestone).where(m.Milestone.id == ms.id)
    if body.expected_version is not None:
        stmt = stmt.where(m.Milestone.version == body.expected_version)
    changed = db.execute(stmt.values(**wanted, version=m.Milestone.version + 1, updated_at=at)
                         .returning(m.Milestone.id)).scalar()
    if changed is None:  # under the Rock lock, only a version mismatch gets here
        db.rollback()
        raise AppError(409, "stale_write", "someone changed this Milestone after you loaded it", current=seen)
    db.execute(update(m.Rock).where(m.Rock.id == rock.id).values(updated_at=at))
    record(db, team_id=rock.team_id, actor_id=user.id, action="milestone.updated", entity_type="milestone",
           entity_id=ms.id, label=label, at=at, changes=changes)  # its name before the edit
    publish(db, rock.team_id, "rocks")
    db.commit()
    db.refresh(ms)
    return _milestone_out(ms, at)

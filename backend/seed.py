"""Idempotent demo seed data for the CSIT Study-Group Real-Time Chat app.

All accounts and messages below are 100% fake demo fixtures for local use.
"""

from __future__ import annotations

from sqlalchemy import select
from sqlalchemy.orm import Session

from backend.auth import hash_password
from backend.config import get_settings
from backend.database import create_db_engine, create_session_factory, init_db
from backend.models import Message, Room, RoomMember, User

DEMO_PASSWORD = "StudyDemo123!"

DEMO_USERS = [
    {
        "email": "alice@example.com",
        "display_name": "Alice (Demo)",
        "password": DEMO_PASSWORD,
    },
    {
        "email": "bob@example.com",
        "display_name": "Bob (Demo)",
        "password": DEMO_PASSWORD,
    },
]

DEMO_ROOMS = [
    {
        "name": "algorithms-prep",
        "topic": "Graphs, DP, and exam problem walkthroughs (demo)",
        "messages": [
            ("alice@example.com", "Welcome to algorithms-prep! Should we start with Dijkstra vs Bellman-Ford?"),
            ("bob@example.com", "Yes! Let's review why Dijkstra breaks on negative edges first."),
            ("alice@example.com", "Good call. I'll drop the recurrence sheet for knapsack after that."),
        ],
    },
    {
        "name": "dbms-lab",
        "topic": "Normalization, indexing, and SQL practice (demo)",
        "messages": [
            ("bob@example.com", "Quick reminder: BCNF check is on Friday's lab sheet."),
            ("alice@example.com", "Thanks! I also sketched an example comparing composite index order."),
        ],
    },
    {
        "name": "os-notes",
        "topic": "Scheduling, deadlocks, and virtual memory Q&A (demo)",
        "messages": [
            ("alice@example.com", "Anyone want to trace Banker's algorithm on the 3-resource sample?"),
            ("bob@example.com", "I'm in. Posting my need matrix once I finish the page replacement table."),
        ],
    },
]


def seed_database(db: Session) -> None:
    """Seed fake demo users, rooms, memberships, and initial messages if absent."""
    users_by_email: dict[str, User] = {}
    for entry in DEMO_USERS:
        user = db.scalar(select(User).where(User.email == entry["email"]))
        if user is None:
            user = User(
                email=entry["email"],
                display_name=entry["display_name"],
                password_hash=hash_password(entry["password"]),
            )
            db.add(user)
            db.flush()
        users_by_email[entry["email"]] = user

    alice = users_by_email["alice@example.com"]

    for room_spec in DEMO_ROOMS:
        room = db.scalar(select(Room).where(Room.name == room_spec["name"]))
        if room is None:
            room = Room(
                name=room_spec["name"],
                topic=room_spec["topic"],
                created_by_id=alice.id,
            )
            db.add(room)
            db.flush()

        for user in users_by_email.values():
            membership = db.scalar(
                select(RoomMember).where(
                    RoomMember.room_id == room.id,
                    RoomMember.user_id == user.id,
                )
            )
            if membership is None:
                db.add(RoomMember(room_id=room.id, user_id=user.id))

        existing_msg = db.scalar(select(Message.id).where(Message.room_id == room.id).limit(1))
        if existing_msg is None:
            for sender_email, body in room_spec["messages"]:
                db.add(
                    Message(
                        room_id=room.id,
                        sender_id=users_by_email[sender_email].id,
                        body=body,
                    )
                )

    db.commit()


def main() -> None:
    settings = get_settings()
    engine = create_db_engine(settings.database_url)
    init_db(engine)
    session_factory = create_session_factory(engine)
    with session_factory() as db:
        seed_database(db)
    print("Seeded demo accounts (alice@example.com, bob@example.com) and 3 study rooms.")


if __name__ == "__main__":
    main()

"""A departing display-identity twin must not move its surviving peer (#152603)."""
import pytest

from persistence.sqlite._holder import StoreHolder
from persistence.sqlite.conversation._store.messages import append_message
from persistence.sqlite.conversation._store.sessions import create_session


def _slots(db, *row_ids):
    placeholders = ",".join("?" * len(row_ids))
    rows = db._read_all(
        f"SELECT id, display_order FROM messages WHERE id IN ({placeholders})",
        list(row_ids),
    )
    return {row["id"]: row["display_order"] for row in rows}


@pytest.mark.parametrize("mode", ["archive", "delete"])
def test_departing_original_keeps_surviving_twin_before_later_turn(tmp_path, mode):
    with StoreHolder(tmp_path / "state.db") as db:
        create_session(db, "s", source="desktop")
        original = append_message(db, "s", role="assistant", content="twin", timestamp=100.0)
        later = append_message(db, "s", role="assistant", content="later turn", timestamp=200.0)
        create_session(db, "noise", source="desktop")
        for index in range(400):
            append_message(db, "noise", role="assistant", content=f"n{index}", timestamp=1.0)
        twin = append_message(db, "s", role="assistant", content="twin", timestamp=100.0)
        # Seed a pre-upgrade twin pair: modern append gives new occurrences separate slots.
        db._execute_write(lambda conn: conn.execute(
            "UPDATE messages SET display_identity = (SELECT display_identity FROM messages WHERE id = ?), "
            "display_order = (SELECT display_order FROM messages WHERE id = ?) WHERE id = ?",
            (original, original, twin),
        ))
        slots = _slots(db, original, later, twin)
        group_slot = slots[original]
        assert slots[twin] == group_slot
        assert slots[later] > group_slot

        if mode == "archive":
            db._execute_write(lambda conn: conn.execute(
                "UPDATE messages SET active = 0 WHERE id = ?", (original,),
            ))
        else:
            db._execute_write(lambda conn: conn.execute(
                "DELETE FROM messages WHERE id = ?", (original,),
            ))

        after = _slots(db, later, twin)
        assert after[twin] == group_slot, "departure must preserve the group's slot, not use a peer id"
        assert after[twin] < after[later]

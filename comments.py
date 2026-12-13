"""Flight comments and permission-scoped database writes."""

import db


def list_comments(flight_id):
    """Return public comments in chronological order, with stable timestamp ties."""
    return db.query("""SELECT c.id, c.flight_id, c.user_id, c.body, c.created_at, u.username
        FROM comments c JOIN users u ON u.id = c.user_id
        WHERE c.flight_id = ? ORDER BY c.created_at, c.id""", [flight_id])


def get_comment(comment_id):
    """Find a comment together with its author and flight owner."""
    rows = db.query("""SELECT c.id, c.flight_id, c.user_id, c.body, c.created_at,
        u.username, f.user_id AS flight_owner_id, owner.username AS owner
        FROM comments c JOIN users u ON u.id = c.user_id
        JOIN flights f ON f.id = c.flight_id JOIN users owner ON owner.id = f.user_id
        WHERE c.id = ?""", [comment_id])
    return rows[0] if rows else None


def form_body(body):
    """Trim outer whitespace and count browser line endings as single characters."""
    return body.replace("\r\n", "\n").replace("\r", "\n").strip()


def body_error(body):
    """Validate the required plain-text comment."""
    if not body:
        return "Enter a comment."
    if "\x00" in body:
        return "Remove null characters from your comment."
    if len(body) > 2000:
        return "Use 2,000 characters or fewer."
    return None


def create(flight_id, user_id, body):
    """Insert a comment if the flight still exists and return its ID."""
    with db.get_connection() as connection:
        cursor = connection.execute(
            """INSERT INTO comments (flight_id, user_id, body)
               SELECT id, ?, ? FROM flights WHERE id = ?""", [user_id, body, flight_id])
        return cursor.lastrowid if cursor.rowcount else None


def update(comment_id, user_id, body):
    """Return whether the author's comment still existed when the edit was saved."""
    with db.get_connection() as connection:
        cursor = connection.execute(
            "UPDATE comments SET body = ? WHERE id = ? AND user_id = ?",
            [body, comment_id, user_id])
        return cursor.rowcount == 1


def delete(comment_id, user_id):
    """Allow the comment author or flight owner to remove a comment."""
    db.execute("""DELETE FROM comments WHERE id = ? AND (user_id = ? OR flight_id IN
        (SELECT id FROM flights WHERE user_id = ?))""", [comment_id, user_id, user_id])

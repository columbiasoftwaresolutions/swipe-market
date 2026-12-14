"""In-memory Venmo handoff for the student rehearsal. No provider calls or bank data."""
import re


def install_preferences(db, User):
    if str(db.engine.url) != "sqlite:///:memory:":
        raise RuntimeError("The payment rehearsal requires disposable staging.")

    class VenmoProfile(db.Model):
        __tablename__ = "demo_venmo_profile"
        user_id = db.Column(db.Integer, db.ForeignKey(User.id), primary_key=True)
        username = db.Column(db.String(30))
        revision = db.Column(db.Integer, nullable=False, default=0)

        @classmethod
        def read(cls, user_id):
            saved = db.session.get(cls, user_id, populate_existing=True)
            return dict(username=saved.username, revision=saved.revision) if saved else dict(username=None, revision=0)

        @classmethod
        def change(cls, user_id, raw, revision):
            if type(revision) is not int or not isinstance(raw, str) or len(raw) > 64:
                return None
            name = raw.strip().removeprefix("@") if raw else None
            if raw and not re.fullmatch(r"[A-Za-z0-9_-]{5,30}", name):
                return None
            saved = db.session.get(cls, user_id, populate_existing=True)
            if revision != (saved.revision if saved else 0):
                return None
            if not saved:
                saved = cls(user_id=user_id, revision=0)
                db.session.add(saved)
            # A removal invalidates all old shares, even if the same handle
            # is added back. Never redirect a prior match to a new recipient.
            if not name or name != saved.username:
                saved.username = name
                saved.revision += 1
                db.session.flush()
            return saved

        @staticmethod
        def seller(row):
            return row.owner_id if row.listing_type == "seller" else row.requester_id

        @staticmethod
        def receipt(row):
            return bool(row.contact_choice and row.contact_choice.received_at is not None)

        @staticmethod
        def record(row, contacts):
            if row.contact_choice is None:
                row.contact_choice = contacts(revision=0)
            return row.contact_choice

        @classmethod
        def bind(cls, row, contacts):
            profile = cls.read(cls.seller(row))
            if profile["username"]:
                cls.record(row, contacts).venmo_revision = profile["revision"]

        @classmethod
        def share(cls, row, contacts, data):
            if set(data) != {"revision", "share_revision", "username"}:
                return False
            seen = data["share_revision"]
            current = row.contact_choice.revision if row.contact_choice else 0
            if type(seen) is not int or (data["username"] != "" and seen != current):
                return False
            saved = cls.change(cls.seller(row), data["username"], data["revision"])
            if saved is None:
                return False
            record = cls.record(row, contacts)
            record.venmo_revision = saved.revision if saved.username else None
            record.revision += 1
            return True

        @classmethod
        def view(cls, row, actor_id, in_window):
            """Only for an active, unblocked match. Never used to compose messages."""
            result = dict(received=cls.receipt(row))
            if result["received"] or row.requester_completed or row.owner_completed:
                return result
            seller_id = cls.seller(row)
            if actor_id != seller_id and not (in_window and row.both_here):
                return result
            contact = row.contact_choice
            profile = cls.read(seller_id)
            shared = bool(profile["username"] and contact and contact.venmo_revision == profile["revision"])
            if actor_id == seller_id:
                result.update(**profile, sharing=shared, share_revision=contact.revision if contact else 0)
            elif shared:
                result["username"] = profile["username"]
            return result

    return VenmoProfile

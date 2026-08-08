import argparse
import time

from . import models
from .db import SessionLocal
from .security import utcnow
from .services import expire_envelopes


def cleanup_once():
    db = SessionLocal()
    try:
        expired = expire_envelopes(db)
        db.query(models.IdempotencyRecord).filter(
            models.IdempotencyRecord.expires_at <= utcnow()
        ).delete(synchronize_session=False)
        db.query(models.RefreshToken).filter(
            models.RefreshToken.expires_at <= utcnow()
        ).delete(synchronize_session=False)
        expired_pairings = db.query(models.Pairing).filter(
            models.Pairing.status.in_(["pending", "claimed"]),
            models.Pairing.expires_at <= utcnow(),
        ).all()
        for pairing in expired_pairings:
            workspace = db.get(models.Workspace, pairing.workspace_id)
            if workspace:
                # A provisional workspace has no durable content. Removing it
                # cascades the inactive Hub/mobile devices and pairing proof.
                db.delete(workspace)
        db.commit()
        return expired
    finally:
        db.close()


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--loop", action="store_true")
    args = parser.parse_args()
    while True:
        cleanup_once()
        if not args.loop:
            return
        time.sleep(60)


if __name__ == "__main__":
    main()

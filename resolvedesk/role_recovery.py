"""Cross-worker admission and completion of a tenant's specialist recovery probe."""
import uuid


class RoleRecovery:
    def __init__(self, store):
        self.store = store
        self.lease_seconds = 120.

    def admit(self, tenant, role, degraded, sampled_at, cooldown):
        """Return (admitted, probing, completion ticket) using the shared database clock."""
        with self.store.db(True) as db:
            if db.backend == "postgresql":
                db.execute("SET LOCAL lock_timeout='100ms'")
            db.execute("INSERT INTO role_recovery(tenant,role,phase,token,deadline,sampled_at) "
                       "VALUES(?,?,'normal','',0,0) ON CONFLICT(tenant,role) DO NOTHING", (tenant,role))
            row = db.execute(db.locked("SELECT * FROM role_recovery WHERE tenant=? AND role=?"),(tenant,role)).fetchone()
            now = db.now()
            phase, token, deadline = row["phase"], row["token"], row["deadline"]
            last_sample = row["sampled_at"]
            if sampled_at is not None and sampled_at >= last_sample:
                last_sample = sampled_at
                if not degraded:
                    phase,token,deadline = "normal","",0.
                elif phase == "normal":
                    phase,token,deadline = "cooldown","",now+cooldown
            if phase in {"cooldown","probing"} and now >= deadline:
                phase,token,deadline = "probing",uuid.uuid4().hex,now+self.lease_seconds
                elected = True
            else:
                elected = False
            db.execute("UPDATE role_recovery SET phase=?,token=?,deadline=?,sampled_at=? WHERE tenant=? AND role=?",
                       (phase,token,deadline,last_sample,tenant,role))
            admitted = elected or phase in {"normal","recovered"}
            return admitted, elected, token if admitted and token else None

    def finish(self, tenant, role, token, healthy, cooldown):
        """Only the live lease or a current recovered generation may change routing."""
        with self.store.db(True) as db:
            if db.backend == "postgresql":
                db.execute("SET LOCAL lock_timeout='100ms'")
            row = db.execute(db.locked("SELECT * FROM role_recovery WHERE tenant=? AND role=?"),(tenant,role)).fetchone()
            now = db.now()
            if not row or not token or row["token"] != token:
                return False
            probe_finished = row["phase"] == "probing" and row["deadline"] > now
            recovery_failed = row["phase"] == "recovered" and not healthy
            if not (probe_finished or recovery_failed):
                return False
            phase = "recovered" if healthy else "cooldown"
            db.execute("UPDATE role_recovery SET phase=?,token=?,deadline=? WHERE tenant=? AND role=?",
                       (phase,uuid.uuid4().hex if healthy else "",0. if healthy else now+cooldown,tenant,role))
            return True

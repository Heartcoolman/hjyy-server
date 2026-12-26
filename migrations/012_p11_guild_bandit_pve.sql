CREATE TABLE IF NOT EXISTS p11_pve_rank (
    week INTEGER,mode TEXT,school INTEGER,tier INTEGER,pid BLOB,team BLOB,score INTEGER,ts INTEGER,
    PRIMARY KEY(week,mode,school,tier,pid)
);
CREATE TABLE IF NOT EXISTS p11_pve_open (
    gid BLOB REFERENCES guilds(gid) ON DELETE CASCADE, week INTEGER, scene INTEGER,
    PRIMARY KEY(gid,week,scene)
);
CREATE TABLE IF NOT EXISTS p11_pve_guest (
    gid BLOB,week INTEGER,pid BLOB,hit INTEGER,heal INTEGER,bear INTEGER,score REAL,
    grade INTEGER,closes INTEGER,paid INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY(gid,week,pid)
);
CREATE UNIQUE INDEX IF NOT EXISTS p11_pve_one_guest_award ON p11_pve_guest(week,pid);
CREATE TABLE IF NOT EXISTS p11_pve_shared (
    kind TEXT PRIMARY KEY, payload TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS p11_pve_completion (
    pid BLOB,period TEXT,play INTEGER,stamp INTEGER,credited INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY(pid,period,play)
);

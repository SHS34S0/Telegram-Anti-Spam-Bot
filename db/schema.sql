CREATE TABLE "users_global"
(
    "user_id"   INTEGER PRIMARY KEY, -- Telegram ID
    "name"      TEXT,
    "username"  TEXT,
    "status"    INTEGER   DEFAULT 0 CHECK ("status" IN (0, 1)),
    "last_seen" TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    "ban_reason" TEXT,
    "ban_date"  TIMESTAMP,
    "avatar_age_min" INTEGER, -- minutes since avatar upload when the profile was saved (statistics)
    "avatar_dc"      INTEGER, -- avatar DC from Telethon when the profile was saved (statistics)
    -- profile when the user was first seen, saved again while avatar_dc is NULL (statistics);
    -- gifts_count NULL = profile never saved
    "bio"              TEXT,
    "channel_id"       INTEGER, -- channel shown in the profile
    "channel_title"    TEXT,
    "channel_username" TEXT,
    "gifts_count"      INTEGER,
    "ai_checks"        INTEGER DEFAULT 0, -- texts of this user checked by AI, cached answers included (statistics)
    "trigger_reason"   TEXT -- last filter that banned or muted the user; admin buttons don't change it (statistics)

);

CREATE TABLE "name_history"
(
    "id"           INTEGER PRIMARY KEY AUTOINCREMENT,
    "user_id"      INTEGER,
    "old_name"     TEXT,
    "old_username" TEXT,
    "change_date"  TIMESTAMP DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE "chat_stats"
(
    "id"         INTEGER PRIMARY KEY AUTOINCREMENT,
    "user_id"    INTEGER,
    -- channels or groups
    "channel_id" INTEGER,
    -- if the date is not known, by default we assign the status "Old Man"
    "join_date"  TIMESTAMP DEFAULT '2000-12-31',
    "msg_count"  INTEGER   DEFAULT 0,
    UNIQUE ("user_id", "channel_id")
);

CREATE TABLE "chat_links"
(
    "chat_id"       INTEGER PRIMARY KEY,
    "owner_id"      INTEGER,
    "rus_language"  INTEGER DEFAULT 0 CHECK ("rus_language" IN (0, 1)),
    "stop_word"     INTEGER DEFAULT 0 CHECK ("stop_word" IN (0, 1)),

    "stop_channel"  INTEGER DEFAULT 1 CHECK ("stop_channel" IN (0, 1)),
    "stop_links"    INTEGER DEFAULT 1 CHECK ("stop_links" IN (0, 1)),
    "card_number"   INTEGER DEFAULT 1 CHECK ("card_number" IN (0, 1)),
    "emoji_checker" INTEGER DEFAULT 0 CHECK ("emoji_checker" IN (0, 1)),
    "reaction_spam" INTEGER DEFAULT 1 CHECK ("reaction_spam" IN (0, 1)),
    "bot_is_admin"  INTEGER DEFAULT 1 CHECK ("bot_is_admin" IN (0, 1)),
    "rights_reminder_date" TIMESTAMP -- last "I have no rights" reply to reported spam, at most once in 7 days
);

CREATE TABLE "photo_hash"
(
    "id"      INTEGER PRIMARY KEY AUTOINCREMENT,
    "hash"    TEXT UNIQUE,
    last_seen TIMESTAMP DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE "admins"
(
    "id"       INTEGER PRIMARY KEY AUTOINCREMENT,
    "chat_id"  INTEGER NOT NULL,
    "admin_id" INTEGER NOT NULL,
    "status"   INTEGER DEFAULT 0 CHECK ("status" IN (0, 1)),
    UNIQUE ("chat_id", "admin_id")
);

CREATE TABLE IF NOT EXISTS "report_mutes"
(
    "admin_id" INTEGER NOT NULL,
    "chat_id"  INTEGER NOT NULL,
    "status"   INTEGER NOT NULL DEFAULT 1 CHECK ("status" IN (0, 1)),
    UNIQUE ("admin_id", "chat_id")
);

--- this may come in handy later
CREATE TRIGGER "track_name_changes"
    BEFORE UPDATE
    ON "users_global"
    FOR EACH ROW
    WHEN (OLD.name IS NOT NEW.name OR OLD.username IS NOT NEW.username)
BEGIN
    INSERT INTO "name_history" ("user_id", "old_name", "old_username")
    VALUES (OLD.user_id, OLD.name, OLD.username);
END;





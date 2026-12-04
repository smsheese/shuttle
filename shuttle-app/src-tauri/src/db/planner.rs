//! Calendar entries the person added, in `app.sqlite` so that backups carry them.

use super::*;
use crate::calendar::planner::{stamp, Entry, EntryDraft, ExternalLink};
use std::collections::HashSet;

pub(super) fn migrate_catalog(conn: &Connection) -> rusqlite::Result<()> {
    conn.execute_batch(
        "
        CREATE TABLE IF NOT EXISTS planner_entries (
            id TEXT PRIMARY KEY,
            data TEXT NOT NULL,
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL
        );
        -- Per occurrence: done, skipped (this one deleted) or alerted.
        CREATE TABLE IF NOT EXISTS planner_marks (
            entry_id TEXT NOT NULL,
            occurrence TEXT NOT NULL,
            state TEXT NOT NULL,
            PRIMARY KEY (entry_id, occurrence, state)
        );
        CREATE TABLE IF NOT EXISTS planner_links (
            id TEXT PRIMARY KEY,
            calendar_id TEXT NOT NULL,
            remote_id TEXT NOT NULL,
            data TEXT NOT NULL
        );
        ",
    )
}

fn to_json<T: serde::Serialize>(value: &T) -> Result<String, DbError> {
    serde_json::to_string(value).map_err(|e| DbError::InvalidInput(e.to_string()))
}

fn map_entry(row: &rusqlite::Row<'_>) -> rusqlite::Result<Option<Entry>> {
    let data: String = row.get(1)?;
    let Ok(draft) = serde_json::from_str::<EntryDraft>(&data) else {
        return Ok(None);
    };
    Ok(Some(Entry {
        id: row.get(0)?,
        draft,
        created_at: row.get(2)?,
        updated_at: row.get(3)?,
    }))
}

const ENTRY_COLS: &str = "id, data, created_at, updated_at";

impl Database {
    pub fn planner_entries(&self) -> Result<Vec<Entry>, DbError> {
        let conn = self.catalog.conn.lock();
        let mut stmt = conn.prepare(&format!(
            "SELECT {ENTRY_COLS} FROM planner_entries ORDER BY created_at"
        ))?;
        let rows = stmt.query_map([], map_entry)?;
        let entries = rows.collect::<Result<Vec<_>, _>>()?;
        Ok(entries.into_iter().flatten().collect())
    }

    pub fn planner_entry(&self, id: &str) -> Result<Entry, DbError> {
        self.catalog
            .conn
            .lock()
            .query_row(
                &format!("SELECT {ENTRY_COLS} FROM planner_entries WHERE id = ?1"),
                params![id],
                map_entry,
            )
            .optional()?
            .flatten()
            .ok_or_else(|| DbError::NotFound(id.to_string()))
    }

    /// Adds an entry, or replaces the one with `id`. The draft must already be validated.
    pub fn save_planner_entry(
        &self,
        id: Option<&str>,
        draft: &EntryDraft,
    ) -> Result<Entry, DbError> {
        let data = to_json(draft)?;
        let now = stamp();
        let id = match id {
            Some(id) => {
                let changed = self.catalog.conn.lock().execute(
                    "UPDATE planner_entries SET data = ?2, updated_at = ?3 WHERE id = ?1",
                    params![id, data, now],
                )?;
                if changed == 0 {
                    return Err(DbError::NotFound(id.to_string()));
                }
                id.to_string()
            }
            None => {
                let id = Uuid::new_v4().to_string();
                self.catalog.conn.lock().execute(
                    "INSERT INTO planner_entries (id, data, created_at, updated_at)
                     VALUES (?1, ?2, ?3, ?3)",
                    params![id, data, now],
                )?;
                id
            }
        };
        self.planner_entry(&id)
    }

    pub fn delete_planner_entry(&self, id: &str) -> Result<(), DbError> {
        let conn = self.catalog.conn.lock();
        conn.execute("DELETE FROM planner_entries WHERE id = ?1", params![id])?;
        conn.execute("DELETE FROM planner_marks WHERE entry_id = ?1", params![id])?;
        Ok(())
    }

    /// `(entry id, occurrence, state)`.
    pub fn planner_marks(&self) -> Result<HashSet<(String, String, String)>, DbError> {
        let conn = self.catalog.conn.lock();
        let mut stmt = conn.prepare("SELECT entry_id, occurrence, state FROM planner_marks")?;
        let rows = stmt.query_map([], |r| Ok((r.get(0)?, r.get(1)?, r.get(2)?)))?;
        rows.collect::<Result<_, _>>().map_err(DbError::from)
    }

    pub fn set_planner_mark(
        &self,
        entry_id: &str,
        occurrence: &str,
        state: &str,
        on: bool,
    ) -> Result<(), DbError> {
        let sql = if on {
            "INSERT OR IGNORE INTO planner_marks (entry_id, occurrence, state) VALUES (?1, ?2, ?3)"
        } else {
            "DELETE FROM planner_marks WHERE entry_id = ?1 AND occurrence = ?2 AND state = ?3"
        };
        self.catalog
            .conn
            .lock()
            .execute(sql, params![entry_id, occurrence, state])?;
        Ok(())
    }

    pub fn add_planner_link(&self, link: &ExternalLink) -> Result<(), DbError> {
        let data = to_json(link)?;
        self.catalog.conn.lock().execute(
            "INSERT INTO planner_links (id, calendar_id, remote_id, data) VALUES (?1, ?2, ?3, ?4)",
            params![link.id, link.calendar_id, link.remote_id, data],
        )?;
        Ok(())
    }

    pub fn planner_links(&self) -> Result<Vec<ExternalLink>, DbError> {
        let conn = self.catalog.conn.lock();
        let mut stmt = conn.prepare("SELECT data FROM planner_links")?;
        let rows = stmt.query_map([], |r| r.get::<_, String>(0))?;
        let data = rows.collect::<Result<Vec<_>, _>>()?;
        Ok(data
            .iter()
            .filter_map(|d| serde_json::from_str(d).ok())
            .collect())
    }
}

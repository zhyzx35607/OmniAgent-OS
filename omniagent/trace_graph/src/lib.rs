//! Versioned agent trace events and a durable segmented append-only store.
//!
//! Each segment is UTF-8 JSONL. A record is an envelope containing the event
//! and a SHA-256 checksum of the compact JSON encoding of that event. Recovery
//! accepts only a valid prefix and truncates the first invalid record and all
//! later segments. A store has one writer at a time; callers that share a path
//! between processes should externally serialize writers.

use serde::{Deserialize, Serialize};
use sha2::{Digest, Sha256};
use std::collections::{HashMap, HashSet};
use std::error::Error;
use std::fmt;
use std::fs::{self, File, OpenOptions};
use std::io::{self, Read, Write};
use std::path::{Path, PathBuf};

pub const TRACE_SCHEMA_VERSION: u32 = 1;
pub const MAX_SCAN_EVENTS: usize = 10_000;
const SEGMENT_PREFIX: &str = "segment-";
const SEGMENT_SUFFIX: &str = ".jsonl";

/// A single immutable observation in an agent run.
///
/// Sequence numbers increase per run but may have gaps. Events from different
/// runs may be interleaved in the same store. The event ID is derived from the
/// run, sequence, and event type, so rebuilding the same event produces the
/// same identifier.
#[derive(Clone, Debug, Deserialize, Eq, PartialEq, Serialize)]
#[serde(deny_unknown_fields)]
pub struct TraceEvent {
    pub schema_version: u32,
    pub event_id: String,
    pub run_id: String,
    pub sequence: u64,
    pub event_type: String,
    pub step_id: Option<String>,
    pub span_id: Option<String>,
    pub parent_span_id: Option<String>,
    #[serde(default)]
    pub causal_links: Vec<String>,
    pub wall_time_ns: i64,
    pub monotonic_ns: u64,
    pub attempt: Option<u32>,
    pub tool_name: Option<String>,
    pub terminal_state: Option<String>,
    pub failure: Option<serde_json::Value>,
}

impl TraceEvent {
    /// Creates an event with a stable ID and otherwise empty optional fields.
    pub fn new(
        run_id: impl Into<String>,
        sequence: u64,
        event_type: impl Into<String>,
        wall_time_ns: i64,
        monotonic_ns: u64,
    ) -> Self {
        let run_id = run_id.into();
        let event_type = event_type.into();
        let event_id = deterministic_event_id(&run_id, sequence, &event_type);
        Self {
            schema_version: TRACE_SCHEMA_VERSION,
            event_id,
            run_id,
            sequence,
            event_type,
            step_id: None,
            span_id: None,
            parent_span_id: None,
            causal_links: Vec::new(),
            wall_time_ns,
            monotonic_ns,
            attempt: None,
            tool_name: None,
            terminal_state: None,
            failure: None,
        }
    }

    pub fn with_step(mut self, step_id: impl Into<String>) -> Self {
        self.step_id = Some(step_id.into());
        self
    }

    pub fn with_span(mut self, span_id: impl Into<String>, parent_span_id: Option<String>) -> Self {
        self.span_id = Some(span_id.into());
        self.parent_span_id = parent_span_id;
        self
    }

    pub fn with_causal_links(mut self, causal_links: Vec<String>) -> Self {
        self.causal_links = causal_links;
        self
    }

    pub fn with_tool_attempt(mut self, attempt: u32, tool_name: impl Into<String>) -> Self {
        self.attempt = Some(attempt);
        self.tool_name = Some(tool_name.into());
        self
    }

    pub fn with_terminal_state(mut self, terminal_state: impl Into<String>) -> Self {
        self.terminal_state = Some(terminal_state.into());
        self
    }

    pub fn with_failure(mut self, failure: serde_json::Value) -> Self {
        self.failure = Some(failure);
        self
    }

    /// Validates the versioned event shape and type-specific field semantics.
    pub fn validate(&self) -> Result<(), TraceError> {
        if self.schema_version != TRACE_SCHEMA_VERSION {
            return Err(TraceError::Invalid(format!(
                "unsupported schema_version {}; expected {}",
                self.schema_version, TRACE_SCHEMA_VERSION
            )));
        }
        for (name, value) in [
            ("event_id", self.event_id.as_str()),
            ("run_id", self.run_id.as_str()),
            ("event_type", self.event_type.as_str()),
        ] {
            if value.trim().is_empty() {
                return Err(TraceError::Invalid(format!("{name} must be non-empty")));
            }
        }
        if self.event_id != deterministic_event_id(&self.run_id, self.sequence, &self.event_type) {
            return Err(TraceError::Invalid(
                "event_id does not match deterministic identity".to_owned(),
            ));
        }
        for (name, value) in [
            ("step_id", self.step_id.as_deref()),
            ("span_id", self.span_id.as_deref()),
            ("parent_span_id", self.parent_span_id.as_deref()),
            ("tool_name", self.tool_name.as_deref()),
            ("terminal_state", self.terminal_state.as_deref()),
        ] {
            if value.is_some_and(|item| item.trim().is_empty()) {
                return Err(TraceError::Invalid(format!(
                    "{name} must be non-empty when set"
                )));
            }
        }
        if self
            .parent_span_id
            .as_ref()
            .zip(self.span_id.as_ref())
            .is_some_and(|(parent, span)| parent == span)
        {
            return Err(TraceError::Invalid(
                "a span cannot be its own parent".to_owned(),
            ));
        }
        let mut links = HashSet::new();
        if self
            .causal_links
            .iter()
            .any(|link| link.trim().is_empty() || link == &self.event_id || !links.insert(link))
        {
            return Err(TraceError::Invalid(
                "causal_links must contain unique non-empty identifiers other than self".to_owned(),
            ));
        }

        let event_type = self.event_type.as_str();
        let (requires_step, requires_span, requires_attempt, terminal) = match event_type {
            "run_started" => (false, false, false, false),
            "run_finished" => (false, false, false, true),
            "step_started" => (true, false, false, false),
            "step_finished" => (true, false, false, true),
            "span_started" => (true, true, false, false),
            "span_finished" => (true, true, false, true),
            "tool_attempt_started" => (true, true, true, false),
            "tool_attempt_finished" => (true, true, true, true),
            _ => {
                return Err(TraceError::Invalid(format!(
                    "unknown event_type {event_type:?}"
                )))
            }
        };
        if requires_step != self.step_id.is_some() {
            return Err(TraceError::Invalid(format!(
                "{event_type} {} a step_id",
                if requires_step {
                    "requires"
                } else {
                    "does not allow"
                }
            )));
        }
        if requires_span != self.span_id.is_some() {
            return Err(TraceError::Invalid(format!(
                "{event_type} {} a span_id",
                if requires_span {
                    "requires"
                } else {
                    "does not allow"
                }
            )));
        }
        if self.parent_span_id.is_some() && self.span_id.is_none() {
            return Err(TraceError::Invalid(
                "parent_span_id requires span_id".to_owned(),
            ));
        }
        if requires_attempt != (self.attempt.is_some() && self.tool_name.is_some()) {
            return Err(TraceError::Invalid(format!(
                "{event_type} requires both attempt and tool_name"
            )));
        }
        if self.attempt == Some(0) {
            return Err(TraceError::Invalid(
                "attempt must be a positive integer".to_owned(),
            ));
        }
        if !requires_attempt && (self.attempt.is_some() || self.tool_name.is_some()) {
            return Err(TraceError::Invalid(format!(
                "{event_type} does not allow attempt or tool_name"
            )));
        }
        if terminal != self.terminal_state.is_some() {
            return Err(TraceError::Invalid(format!(
                "{event_type} {} a terminal_state",
                if terminal {
                    "requires"
                } else {
                    "does not allow"
                }
            )));
        }
        if let Some(state) = self.terminal_state.as_deref() {
            if !matches!(state, "succeeded" | "failed" | "cancelled" | "timed_out") {
                return Err(TraceError::Invalid(format!(
                    "unknown terminal_state {state:?}"
                )));
            }
            if state == "failed" && self.failure.is_none() {
                return Err(TraceError::Invalid(
                    "failure terminal_state requires failure provenance".to_owned(),
                ));
            }
            if state != "failed" && self.failure.is_some() {
                return Err(TraceError::Invalid(
                    "failure provenance is only valid for failed terminal_state".to_owned(),
                ));
            }
        } else if self.failure.is_some() {
            return Err(TraceError::Invalid(
                "failure provenance requires a terminal_state".to_owned(),
            ));
        }
        if let Some(failure) = self.failure.as_ref() {
            let details = failure.as_object().ok_or_else(|| {
                TraceError::Invalid("failure provenance must be an object".to_owned())
            })?;
            for key in ["source", "message"] {
                if !details
                    .get(key)
                    .and_then(serde_json::Value::as_str)
                    .is_some_and(|value| !value.trim().is_empty())
                {
                    return Err(TraceError::Invalid(format!(
                        "failure provenance requires non-empty {key}"
                    )));
                }
            }
        }
        Ok(())
    }
}

/// Derives a stable full-length SHA-256 event ID from its sequence identity.
pub fn deterministic_event_id(run_id: &str, sequence: u64, event_type: &str) -> String {
    let mut digest = Sha256::new();
    digest.update((run_id.len() as u64).to_be_bytes());
    digest.update(run_id.as_bytes());
    digest.update(sequence.to_be_bytes());
    digest.update((event_type.len() as u64).to_be_bytes());
    digest.update(event_type.as_bytes());
    format!("evt_{}", encode_hex(&digest.finalize()))
}

/// Errors returned by validation, persistence, and bounded range queries.
#[derive(Debug)]
pub enum TraceError {
    Io(io::Error),
    Json(serde_json::Error),
    Invalid(String),
}

impl fmt::Display for TraceError {
    fn fmt(&self, formatter: &mut fmt::Formatter<'_>) -> fmt::Result {
        match self {
            Self::Io(error) => write!(formatter, "trace store I/O error: {error}"),
            Self::Json(error) => write!(formatter, "trace record JSON error: {error}"),
            Self::Invalid(detail) => write!(formatter, "invalid trace: {detail}"),
        }
    }
}

impl Error for TraceError {
    fn source(&self) -> Option<&(dyn Error + 'static)> {
        match self {
            Self::Io(error) => Some(error),
            Self::Json(error) => Some(error),
            Self::Invalid(_) => None,
        }
    }
}

impl From<io::Error> for TraceError {
    fn from(error: io::Error) -> Self {
        Self::Io(error)
    }
}

impl From<serde_json::Error> for TraceError {
    fn from(error: serde_json::Error) -> Self {
        Self::Json(error)
    }
}

/// Durable segmented store. Each successful append is newline-terminated and
/// synced before it is acknowledged. A failed write poisons this handle; reopen
/// it to recover any uncertain tail before appending again.
pub struct Store {
    root: PathBuf,
    segment_max_bytes: u64,
    current_segment: Option<u64>,
    current_len: u64,
    last_sequence_by_run: HashMap<String, u64>,
    event_ids: HashSet<String>,
    events: Vec<TraceEvent>,
    poisoned: bool,
}

#[derive(Deserialize, Serialize)]
#[serde(deny_unknown_fields)]
struct RecordEnvelope {
    checksum: String,
    event: TraceEvent,
}

impl Store {
    /// Opens or creates a store. `segment_max_bytes` controls when a new
    /// segment begins; an individual record larger than the limit is allowed
    /// in its own segment.
    pub fn open(path: impl AsRef<Path>, segment_max_bytes: u64) -> Result<Self, TraceError> {
        if segment_max_bytes == 0 {
            return Err(TraceError::Invalid(
                "segment_max_bytes must be greater than zero".to_owned(),
            ));
        }
        let root = path.as_ref().to_path_buf();
        fs::create_dir_all(&root)?;
        let mut store = Self {
            root,
            segment_max_bytes,
            current_segment: None,
            current_len: 0,
            last_sequence_by_run: HashMap::new(),
            event_ids: HashSet::new(),
            events: Vec::new(),
            poisoned: false,
        };
        store.recover()?;
        Ok(store)
    }

    /// Revalidates all segment records and repairs the first invalid tail.
    /// Valid records before the fault remain available and later segments are
    /// removed because their sequence depends on the truncated record.
    pub fn recover(&mut self) -> Result<usize, TraceError> {
        self.last_sequence_by_run.clear();
        self.event_ids.clear();
        self.events.clear();
        self.current_segment = None;
        self.current_len = 0;
        self.poisoned = false;

        let mut segments = list_segments(&self.root)?;
        segments.sort_by_key(|(index, _)| *index);
        let mut recovered = 0;
        let mut previous_segment = None;
        let mut fault_at = None;

        for (position, (index, path)) in segments.iter().enumerate() {
            if previous_segment.is_some_and(|previous| *index != previous + 1) {
                fault_at = Some(position);
                break;
            }
            previous_segment = Some(*index);
            let mut bytes = Vec::new();
            File::open(path)?.read_to_end(&mut bytes)?;
            let mut offset = 0usize;
            let mut valid_len = 0usize;
            while offset < bytes.len() {
                let Some(relative_end) = bytes[offset..].iter().position(|byte| *byte == b'\n')
                else {
                    break;
                };
                let end = offset + relative_end;
                if end == offset {
                    break;
                }
                let record = match serde_json::from_slice::<RecordEnvelope>(&bytes[offset..end]) {
                    Ok(record) => record,
                    Err(_) => break,
                };
                let event_bytes = match canonical_event_bytes(&record.event) {
                    Ok(event_bytes) => event_bytes,
                    Err(_) => break,
                };
                if record.checksum != checksum_hex(&event_bytes)
                    || record.event.validate().is_err()
                    || self
                        .last_sequence_by_run
                        .get(&record.event.run_id)
                        .is_some_and(|previous| record.event.sequence <= *previous)
                    || self.event_ids.contains(&record.event.event_id)
                {
                    break;
                }
                self.last_sequence_by_run
                    .insert(record.event.run_id.clone(), record.event.sequence);
                self.event_ids.insert(record.event.event_id.clone());
                self.events.push(record.event);
                recovered += 1;
                offset = end + 1;
                valid_len = offset;
            }

            if valid_len != bytes.len() {
                if valid_len == 0 {
                    fault_at = Some(position);
                } else {
                    let file = OpenOptions::new().write(true).open(path)?;
                    file.set_len(valid_len as u64)?;
                    file.sync_all()?;
                    fault_at = Some(position + 1);
                    self.current_segment = Some(*index);
                    self.current_len = valid_len as u64;
                }
                break;
            }
            self.current_segment = Some(*index);
            self.current_len = bytes.len() as u64;
        }

        if let Some(position) = fault_at {
            for (_, path) in segments.into_iter().skip(position) {
                if path.exists() {
                    fs::remove_file(path)?;
                }
            }
        }
        Ok(recovered)
    }

    /// Appends and syncs a valid event. Per-run sequence numbers must strictly
    /// increase; gaps are allowed because events may be filtered at ingestion.
    pub fn append(&mut self, event: &TraceEvent) -> Result<(), TraceError> {
        if self.poisoned {
            return Err(TraceError::Invalid(
                "store handle is poisoned; reopen it to recover".to_owned(),
            ));
        }
        event.validate()?;
        if self.event_ids.contains(&event.event_id) {
            return Err(TraceError::Invalid(format!(
                "duplicate event_id {}",
                event.event_id
            )));
        }
        if self
            .last_sequence_by_run
            .get(&event.run_id)
            .is_some_and(|previous| event.sequence <= *previous)
        {
            return Err(TraceError::Invalid(format!(
                "sequence {} does not follow the last sequence for run {}",
                event.sequence, event.run_id
            )));
        }

        let event_value = serde_json::to_value(event)?;
        let event_bytes = serde_json::to_vec(&event_value)?;
        let envelope = RecordEnvelope {
            checksum: checksum_hex(&event_bytes),
            event: event.clone(),
        };
        let mut record_bytes = serde_json::to_vec(&serde_json::json!({
            "checksum": envelope.checksum,
            "event": event_value,
        }))?;
        record_bytes.push(b'\n');
        let record_len = record_bytes.len() as u64;
        let (segment_index, segment_len) = match self.current_segment {
            Some(index)
                if self.current_len == 0
                    || self.current_len.saturating_add(record_len) <= self.segment_max_bytes =>
            {
                (index, self.current_len)
            }
            Some(index) => (index + 1, 0),
            None => (0, 0),
        };
        let path = segment_path(&self.root, segment_index);
        let existed = path.exists();
        let result = (|| -> Result<(), TraceError> {
            let mut file = OpenOptions::new().create(true).append(true).open(&path)?;
            file.write_all(&record_bytes)?;
            file.sync_all()?;
            if !existed {
                File::open(&self.root)?.sync_all()?;
            }
            Ok(())
        })();
        if let Err(error) = result {
            self.poisoned = true;
            return Err(error);
        }

        self.current_segment = Some(segment_index);
        self.current_len = segment_len + record_len;
        self.last_sequence_by_run
            .insert(event.run_id.clone(), event.sequence);
        self.event_ids.insert(event.event_id.clone());
        self.events.push(event.clone());
        Ok(())
    }

    /// Returns at most `limit` events for one inclusive per-run sequence range.
    /// The hard limit prevents callers from accidentally materializing an
    /// unbounded result. Results are in increasing sequence order.
    pub fn scan_range(
        &self,
        run_id: &str,
        from_sequence: u64,
        to_sequence: u64,
        limit: usize,
    ) -> Result<Vec<TraceEvent>, TraceError> {
        if from_sequence > to_sequence {
            return Err(TraceError::Invalid(
                "from_sequence must not exceed to_sequence".to_owned(),
            ));
        }
        if limit == 0 || limit > MAX_SCAN_EVENTS {
            return Err(TraceError::Invalid(format!(
                "limit must be between 1 and {MAX_SCAN_EVENTS}"
            )));
        }
        let mut events: Vec<_> = self
            .events
            .iter()
            .filter(|event| {
                event.run_id == run_id && (from_sequence..=to_sequence).contains(&event.sequence)
            })
            .take(limit)
            .cloned()
            .collect();
        events.sort_by_key(|event| event.sequence);
        Ok(events)
    }

    pub fn event_count(&self) -> usize {
        self.events.len()
    }

    pub fn segment_directory(&self) -> &Path {
        &self.root
    }
}

fn list_segments(root: &Path) -> Result<Vec<(u64, PathBuf)>, TraceError> {
    let mut segments = Vec::new();
    for entry in fs::read_dir(root)? {
        let entry = entry?;
        let path = entry.path();
        if !path.is_file() {
            continue;
        }
        let Some(name) = path.file_name().and_then(|name| name.to_str()) else {
            continue;
        };
        let Some(index) = name
            .strip_prefix(SEGMENT_PREFIX)
            .and_then(|name| name.strip_suffix(SEGMENT_SUFFIX))
            .and_then(|digits| digits.parse::<u64>().ok())
        else {
            continue;
        };
        segments.push((index, path));
    }
    Ok(segments)
}

fn segment_path(root: &Path, index: u64) -> PathBuf {
    root.join(format!("{SEGMENT_PREFIX}{index:020}{SEGMENT_SUFFIX}"))
}

fn checksum_hex(bytes: &[u8]) -> String {
    encode_hex(&Sha256::digest(bytes))
}

fn canonical_event_bytes(event: &TraceEvent) -> Result<Vec<u8>, TraceError> {
    Ok(serde_json::to_vec(&serde_json::to_value(event)?)?)
}

fn encode_hex(bytes: &[u8]) -> String {
    const DIGITS: &[u8; 16] = b"0123456789abcdef";
    let mut result = String::with_capacity(bytes.len() * 2);
    for byte in bytes {
        result.push(DIGITS[(byte >> 4) as usize] as char);
        result.push(DIGITS[(byte & 0x0f) as usize] as char);
    }
    result
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::sync::atomic::{AtomicU64, Ordering};

    static NEXT_TEMP: AtomicU64 = AtomicU64::new(0);

    fn temp_dir() -> PathBuf {
        let unique = NEXT_TEMP.fetch_add(1, Ordering::Relaxed);
        let path =
            std::env::temp_dir().join(format!("omniagent-trace-{}-{unique}", std::process::id()));
        let _ = fs::remove_dir_all(&path);
        path
    }

    fn run_event(sequence: u64) -> TraceEvent {
        TraceEvent::new("run-a", sequence, "run_started", 100, 10)
    }

    fn finished_tool(sequence: u64, state: &str) -> TraceEvent {
        let event = TraceEvent::new("run-a", sequence, "tool_attempt_finished", 90, 20)
            .with_step("step-1")
            .with_span("span-1", Some("root-span".to_owned()))
            .with_tool_attempt(2, "search")
            .with_terminal_state(if state == "failure" {
                "failed"
            } else {
                "succeeded"
            });
        if state == "failure" {
            event.with_failure(serde_json::json!({
                "source": "tool",
                "message": "timeout on attempt"
            }))
        } else {
            event
        }
    }

    #[test]
    fn deterministic_ids_and_terminal_validation_are_stable() {
        let first = TraceEvent::new("run-a", 7, "run_started", 100, 10);
        let second = TraceEvent::new("run-a", 7, "run_started", 999, 999);
        assert_eq!(first.event_id, second.event_id);
        first.validate().expect("well-formed run start");
        TraceEvent::new("run-a", 8, "run_started", -1, 11)
            .validate()
            .expect("signed wall clock supports skew and pre-epoch times");

        let invalid = TraceEvent::new("run-a", 8, "tool_attempt_finished", 110, 20)
            .with_step("step-1")
            .with_span("span-1", None)
            .with_tool_attempt(1, "search")
            .with_terminal_state("failed")
            .with_failure(serde_json::json!({"source": "", "message": "timeout"}));
        assert!(invalid.validate().is_err());

        let zero_attempt = TraceEvent::new("run-a", 9, "tool_attempt_finished", 110, 20)
            .with_step("step-1")
            .with_span("span-1", None)
            .with_tool_attempt(0, "search")
            .with_terminal_state("succeeded");
        assert!(zero_attempt.validate().is_err());

        let self_link = TraceEvent::new("run-a", 10, "run_started", 110, 21)
            .with_causal_links(vec![deterministic_event_id("run-a", 10, "run_started")]);
        assert!(self_link.validate().is_err());
    }

    #[test]
    fn appends_segments_and_returns_bounded_ordered_ranges() {
        let path = temp_dir();
        let mut store = Store::open(&path, 1).expect("create store");
        store.append(&run_event(1)).expect("append run event");
        store
            .append(&finished_tool(2, "success"))
            .expect("append tool event");
        assert_eq!(store.scan_range("run-a", 2, 9, 1).unwrap().len(), 1);
        assert_eq!(store.scan_range("run-a", 0, 9, 10).unwrap()[0].sequence, 1);
        assert_eq!(list_segments(&path).unwrap().len(), 2);
        assert!(store
            .scan_range("run-a", 0, 9, MAX_SCAN_EVENTS + 1)
            .is_err());
        fs::remove_dir_all(path).unwrap();
    }

    #[test]
    fn recovery_truncates_a_corrupt_tail_and_keeps_the_valid_prefix() {
        let path = temp_dir();
        {
            let mut store = Store::open(&path, 10_000).expect("create store");
            store.append(&run_event(1)).unwrap();
            store.append(&finished_tool(2, "failure")).unwrap();
        }
        let segment = segment_path(&path, 0);
        OpenOptions::new()
            .append(true)
            .open(&segment)
            .unwrap()
            .write_all(b"{corrupt tail}\n")
            .unwrap();

        let mut recovered = Store::open(&path, 10_000).expect("recover store");
        assert_eq!(recovered.event_count(), 2);
        assert_eq!(recovered.recover().unwrap(), 2);
        recovered
            .append(
                &TraceEvent::new("run-a", 3, "run_finished", 80, 30)
                    .with_terminal_state("succeeded"),
            )
            .unwrap();
        assert_eq!(recovered.scan_range("run-a", 1, 3, 10).unwrap().len(), 3);
        fs::remove_dir_all(path).unwrap();
    }

    #[test]
    fn recovery_discards_later_segments_after_a_bad_record() {
        let path = temp_dir();
        {
            let mut store = Store::open(&path, 1).expect("create store");
            store.append(&run_event(1)).unwrap();
            store.append(&finished_tool(2, "success")).unwrap();
        }
        let first_segment = segment_path(&path, 0);
        OpenOptions::new()
            .append(true)
            .open(first_segment)
            .unwrap()
            .write_all(b"broken\n")
            .unwrap();

        let store = Store::open(&path, 1).expect("recover store");
        assert_eq!(store.event_count(), 1);
        assert_eq!(list_segments(&path).unwrap().len(), 1);
        fs::remove_dir_all(path).unwrap();
    }

    #[test]
    fn recovery_removes_a_corrupt_first_record_of_a_later_segment() {
        let path = temp_dir();
        {
            let mut store = Store::open(&path, 1).expect("create store");
            store.append(&run_event(1)).unwrap();
            store.append(&finished_tool(2, "success")).unwrap();
        }
        let second_segment = segment_path(&path, 1);
        let mut record: serde_json::Value =
            serde_json::from_slice(&fs::read(&second_segment).unwrap()).unwrap();
        record["checksum"] = serde_json::Value::String("f".repeat(64));
        let mut corrupted = serde_json::to_vec(&record).unwrap();
        corrupted.push(b'\n');
        fs::write(&second_segment, corrupted).unwrap();

        let mut store = Store::open(&path, 1).expect("recover store");
        assert!(!second_segment.exists());
        assert_eq!(store.event_count(), 1);
        store.append(&finished_tool(2, "success")).unwrap();
        assert_eq!(list_segments(&path).unwrap().len(), 2);
        assert_eq!(store.event_count(), 2);
        fs::remove_dir_all(path).unwrap();
    }
}

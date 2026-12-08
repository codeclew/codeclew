//! Separate machine-owned records preserve authored YAML comments and manual prose.
use super::{bytes, digest, invalid, io_error, model::*};
use crate::error::{ClewError, ErrorCode};
use serde::{Deserialize, Serialize, de::DeserializeOwned};
use serde_json::{Value, json};
use std::collections::BTreeMap;
use std::fs::{self, File, OpenOptions};
use std::io::{Read, Write};
use std::os::fd::AsRawFd;
use std::os::unix::fs::OpenOptionsExt;
use std::path::{Component, Path, PathBuf};

pub const MAX_RECORD: u64 = 128 * 1024 * 1024;
pub const MAX_RECORDS: usize = 1024;
const DOCS_HELP: &str = include_str!("../../assets/documentation/help.html");

#[path = "narrative_input.rs"]
mod narrative_input;
pub use narrative_input::read_narrative;

#[derive(Debug)]
pub struct Repository {
    pub(crate) storage_lease: Option<std::sync::Arc<File>>,
    pub root: PathBuf,
    pub manifest: Manifest,
    pub(crate) portable_read_only: bool,
    pub(crate) object_database:
        std::sync::Mutex<Option<(String, std::sync::Arc<super::sqlite_objects::SqliteObjects>)>>,
}

/// Parsed documentation inputs. The serialized fields preserve the existing
/// input digest contract. Capturing this value is a bounded sequential read,
/// not an atomic filesystem snapshot or authority for native analyzer reuse.
#[derive(Debug, Clone, Serialize, Deserialize, PartialEq)]
#[serde(rename_all = "camelCase", deny_unknown_fields)]
pub struct RepositoryInputs {
    pub manifest: Manifest,
    pub services: BTreeMap<String, Service>,
    #[serde(default, skip_serializing_if = "BTreeMap::is_empty")]
    pub external_services: BTreeMap<String, super::external_services::ExternalService>,
    #[serde(default, skip_serializing_if = "BTreeMap::is_empty")]
    pub library_bindings: BTreeMap<String, super::library_bindings::Binding>,
    pub interactions: BTreeMap<String, Interaction>,
    pub scenarios: BTreeMap<String, Scenario>,
    #[serde(default, skip_serializing_if = "BTreeMap::is_empty")]
    pub process_states: BTreeMap<String, super::process_states::ProcessStates>,
    pub entities: BTreeMap<String, super::entities::Entity>,
    pub notes: BTreeMap<String, Value>,
    pub evidence_expectations: BTreeMap<String, super::evidence_package::Expectation>,
    pub update_policies: BTreeMap<String, super::updates::Policy>,
    pub update_state: super::updates::State,
}

pub struct WriteLock(File);
impl Drop for WriteLock {
    fn drop(&mut self) {
        let _ = unsafe { libc::flock(self.0.as_raw_fd(), libc::LOCK_UN) };
    }
}

pub fn valid_id(id: &str) -> bool {
    !id.is_empty()
        && id.len() <= 100
        && id.bytes().next().is_some_and(|c| c.is_ascii_alphabetic())
        && id
            .bytes()
            .all(|c| c.is_ascii_alphanumeric() || c == b'-' || c == b'_')
}

pub fn relative(path: &str) -> Result<(), ClewError> {
    if path.is_empty()
        || path.contains('\\')
        || path.contains(':')
        || Path::new(path)
            .components()
            .any(|c| !matches!(c, Component::Normal(_)))
    {
        return Err(invalid(
            "documentation path must stay inside its declared root",
        ));
    }
    Ok(())
}

pub fn read<T: DeserializeOwned>(path: &Path, limit: u64) -> Result<T, ClewError> {
    let data = read_bytes(path, limit)?;
    parse_input(&data, &path.display().to_string())
}

fn parse_input<T: DeserializeOwned>(data: &[u8], input: &str) -> Result<T, ClewError> {
    serde_yaml_ng::from_slice(data).map_err(|_| {
        let detail = serde_path_to_error::deserialize::<_, T>(serde_yaml_ng::Deserializer::from_slice(data)).err();
        let safe = |text: &str| text.len() <= 256 && text.chars().all(|c| c.is_ascii_alphanumeric() || "_.[]".contains(c));
        let mut field = detail.as_ref().map(|e| e.path().to_string()).filter(|p| safe(p)).unwrap_or_else(|| "$".into());
        let message = detail.as_ref().map(|e| e.inner().to_string()).unwrap_or_default();
        let mut reason = "CLOSED_SCHEMA_OR_SYNTAX_VIOLATION";
        for (pattern, kind) in [("missing field `", "MISSING_REQUIRED_FIELD"), ("unknown field `", "UNKNOWN_FIELD")] {
            if let Some(rest) = message.split_once(pattern).map(|(_, rest)| rest) {
                reason = kind;
                if let Some(name) = rest.split('`').next().filter(|v| safe(v)) {
                    field = if field == "." || field == "$" { name.into() } else { format!("{field}.{name}") };
                }
                break;
            }
        }
        let mut error = invalid("documentation input violates its closed JSON/YAML schema");
        error.details = Some(Box::new(json!({"reason":reason,"input":input,"field":field,"constraint":"one record matching the closed JSON/YAML schema; no bytes were applied"})));
        if data.len() <= 256 * 1024
            && let Ok(value) = serde_yaml_ng::from_slice::<serde_yaml_ng::Value>(data)
            && let Some(id) = value.get("id").and_then(|id| id.as_str()).filter(|id| valid_id(id))
        {
            error.details.as_mut().unwrap()["recordId"] = json!(id);
        }
        error
    })
}

pub(super) fn read_bytes(path: &Path, limit: u64) -> Result<Vec<u8>, ClewError> {
    let metadata = fs::symlink_metadata(path).map_err(io_error)?;
    if !metadata.is_file() || metadata.len() > limit {
        return Err(invalid("documentation input is not a bounded regular file"));
    }
    let data = fs::read(path).map_err(io_error)?;
    if data.len() as u64 > limit {
        return Err(invalid("documentation input grew beyond its bound"));
    }
    Ok(data)
}

/// Explicit authored-put transport; other readers retain regular-file-only semantics.
pub(super) fn read_authored<T: DeserializeOwned>(path: &Path, limit: u64) -> Result<T, ClewError> {
    if path.as_os_str() != std::ffi::OsStr::new("-") {
        return read(path, limit);
    }
    read_authored_stream(std::io::stdin().lock(), limit)
}

fn read_authored_stream<T: DeserializeOwned>(
    reader: impl Read,
    limit: u64,
) -> Result<T, ClewError> {
    let mut data = Vec::new();
    reader
        .take(limit.saturating_add(1))
        .read_to_end(&mut data)
        .map_err(io_error)?;
    if data.len() as u64 > limit {
        return Err(invalid(
            "authored stdin exceeds its command byte limit; no input was applied",
        ));
    }
    if data.iter().all(u8::is_ascii_whitespace) {
        return Err(invalid(
            "authored stdin is empty; supply one JSON/YAML record",
        ));
    }
    parse_input(&data, "stdin")
}

pub fn safe_url(url: &str) -> bool {
    let Some(rest) = url.strip_prefix("https://") else {
        return false;
    };
    let host = rest.split('/').next().unwrap_or("");
    !host.is_empty()
        && !host.contains('@')
        && !url.contains(['?', '#', '\\'])
        && !url.chars().any(|c| c.is_whitespace() || c.is_control())
}

impl Repository {
    pub fn init(root: &Path, title: &str) -> Result<Value, ClewError> {
        if title.trim().is_empty() || title.len() > 512 {
            return Err(invalid("documentation title is required"));
        }
        fs::create_dir_all(root).map_err(io_error)?;
        let root = root.canonicalize().map_err(io_error)?;
        let manifest = Manifest {
            schema: format!("codeclew-documentation/{VERSION}"),
            title: title.into(),
        };
        let mut repo = Self {
            root,
            manifest,
            portable_read_only: false,
            object_database: Default::default(),
            storage_lease: None,
        };
        let path = repo.path("codeclew-docs.yaml")?;
        let new_root = !path.exists();
        if !new_root {
            let current: Manifest = read(&path, MAX_RECORD)?;
            validate_manifest_schema(&current)?;
            if current != repo.manifest {
                return Err(invalid(
                    "documentation root already has a different manifest",
                ));
            }
        }
        // Only an entirely absent private root can denote a fresh Git clone.
        // A partial cache is damaged local state, never an implicit reset.
        let private_state_absent = !repo.path(".codeclew")?.try_exists().map_err(io_error)?;
        repo.storage_lease = Some(super::storage::lease(&repo, false)?);
        let _lock = repo.lock()?;
        if new_root || private_state_absent {
            // Publish the SQLite layout before the new root manifest. If this
            // process is interrupted, a retry still sees an uninitialized root
            // and can complete activation.
            super::object_layout::activate(&repo)?;
        } else {
            super::object_layout::ensure_current(&repo)?;
        }
        if path.exists() {
            let current: Manifest = read(&path, MAX_RECORD)?;
            if current != repo.manifest {
                return Err(invalid(
                    "documentation root already has a different manifest",
                ));
            }
        } else {
            let encoded = serde_yaml_ng::to_string(&repo.manifest).map_err(io_error)?;
            repo.atomic("codeclew-docs.yaml", encoded.as_bytes())?;
        }
        for directory in [
            "catalog/services",
            "catalog/interactions",
            "scenarios",
            "narratives",
            "docs",
            "evidence",
            ".codeclew/bindings",
            ".codeclew/cache",
        ] {
            fs::create_dir_all(repo.path(directory)?).map_err(io_error)?;
        }
        let ignore = repo.path(".gitignore")?;
        let old = if ignore.exists() {
            fs::read_to_string(&ignore).map_err(io_error)?
        } else {
            String::new()
        };
        if !old.lines().any(|line| line.trim() == "/.codeclew/") {
            repo.atomic(
                ".gitignore",
                format!(
                    "{}{}/.codeclew/\n",
                    old,
                    if old.is_empty() || old.ends_with('\n') {
                        ""
                    } else {
                        "\n"
                    }
                )
                .as_bytes(),
            )?;
        }
        for (name, content) in [
            ("docs/help.html", DOCS_HELP),
            (
                "docs/runbooks.html",
                include_str!("../../assets/documentation/runbooks.html"),
            ),
            (
                "examples/first-document.py",
                include_str!("../../assets/documentation/examples/first-document.py"),
            ),
            (
                "examples/service-source.json",
                include_str!("../../assets/documentation/examples/service-source.json"),
            ),
            (
                "examples/service.json",
                include_str!("../../assets/documentation/examples/service.json"),
            ),
            (
                "examples/interaction.json",
                include_str!("../../assets/documentation/examples/interaction.json"),
            ),
            (
                "examples/scenario.yaml",
                include_str!("../../assets/documentation/examples/scenario.yaml"),
            ),
        ] {
            if !repo.path(name)?.exists() {
                repo.atomic(name, content.as_bytes())?;
            }
        }
        let renderer_guide = repo.renderer_guide()?;
        let instructions = format!(
            "# Documentation ownership\n\nUse clew docs commands to register services, capture evidence and read saved Work.\nBind relocated checkouts with clew docs bind. Reuse saved snapshots when available;\nrun clew docs check only for initial capture or an authorized evidence refresh.\nFor documentation, author original.json or Markdown from the retained evidence,\nthen use the packaged skill's page_citations.py compose/update-original/bind and\nreader_export_check.py finalize with its Markdown renderer. This is the supported\ndocument publication path; no native proposal, page or coordinator writer remains.\nOpen {renderer_guide}#markdown-renderer for the renderer install, preview and update\ncommands. Run them from this documentation root with Node.js 20 or later.\nExplain inputs, sequence, contracts, effects, failures and outcomes with source\nreferences. Preserve asynchronous and declared boundaries and all limitations.\nSyntax/declarations are not compiler or runtime proof. Read pagination and\ncontinuations fully before claiming coverage. Keep user originals, notes, source\nbindings, caches, execution accounts and immutable history. Old exports remain\nreadable; regenerate only from explicitly authored originals via the human path.\nFor a failed Check collect supported diagnostics before retrying capture.\nTransfer source fragments or logs only within the user's sharing authorization.\n"
        );
        let instructions_path = if repo.path("AGENTS.md")?.exists() {
            "AGENTS.codeclew-docs.md"
        } else {
            "AGENTS.md"
        };
        if !repo.path(instructions_path)?.exists() {
            repo.atomic(instructions_path, instructions.as_bytes())?;
        }
        let first_document = repo.path("examples/first-document.py")?;
        let starter_command = format!(
            "python3 '{}' capture --help",
            first_document.to_string_lossy().replace('\'', "'\\''")
        );
        Ok(
            json!({"schema":"codeclew-docs-init/1.0", "status":"READY", "inputDigest":repo.input_digest()?,
                "help":repo.path("docs/help.html")?, "runbooks":repo.path("docs/runbooks.html")?,
                "firstDocument":first_document, "rendererGuide":repo.path(&renderer_guide)?,
                "nextAction":format!("Run {starter_command} to prepare a source-bound first overview without model calls.")}),
        )
    }

    /// Older roots retain their shipped or edited help. Use a fresh sibling
    /// so both the init result and new instructions lead to the current guide.
    fn renderer_guide(&self) -> Result<String, ClewError> {
        fn matches_help(path: &Path, metadata: &fs::Metadata) -> bool {
            if !metadata.is_file() || metadata.len() != DOCS_HELP.len() as u64 {
                return false;
            }
            let mut text = Vec::new();
            File::open(path)
                .and_then(|file| file.take(DOCS_HELP.len() as u64 + 1).read_to_end(&mut text))
                .is_ok()
                && text == DOCS_HELP.as_bytes()
        }

        let help = self.path("docs/help.html")?;
        if matches_help(&help, &fs::symlink_metadata(&help).map_err(io_error)?) {
            return Ok("docs/help.html".into());
        }

        let directory = self.path("docs")?;
        let mut number = 1_u64;
        loop {
            let name = if number == 1 {
                "help.codeclew.html".into()
            } else {
                format!("help.codeclew-{number}.html")
            };
            number += 1;
            let path = directory.join(&name);
            match fs::symlink_metadata(&path) {
                Ok(metadata) if matches_help(&path, &metadata) => {
                    return Ok(format!("docs/{name}"));
                }
                Ok(_) => continue,
                Err(error) if error.kind() == std::io::ErrorKind::NotFound => {}
                Err(error) => return Err(io_error(error)),
            }
            let mut temp = tempfile::NamedTempFile::new_in(&directory).map_err(io_error)?;
            temp.write_all(DOCS_HELP.as_bytes()).map_err(io_error)?;
            temp.as_file().sync_all().map_err(io_error)?;
            match temp.persist_noclobber(&path) {
                Ok(_) => {
                    File::open(&directory)
                        .and_then(|file| file.sync_all())
                        .map_err(io_error)?;
                    return Ok(format!("docs/{name}"));
                }
                Err(error) if error.error.kind() == std::io::ErrorKind::AlreadyExists => continue,
                Err(error) => return Err(io_error(error)),
            }
        }
    }

    pub fn open(root: &Path) -> Result<Self, ClewError> {
        Self::open_storage(root, false)
    }

    pub(super) fn open_storage(root: &Path, exclusive: bool) -> Result<Self, ClewError> {
        let root = root.canonicalize().map_err(io_error)?;
        let mut provisional = Self {
            root,
            portable_read_only: false,
            object_database: Default::default(),
            storage_lease: None,
            manifest: Manifest {
                schema: String::new(),
                title: String::new(),
            },
        };
        let manifest_path = provisional.path("codeclew-docs.yaml")?;
        if !manifest_path.try_exists().map_err(io_error)? {
            let has_state = [".codeclew", "catalog", "scenarios"]
                .iter()
                .any(|p| provisional.root.join(p).exists());
            let mut error = super::object_layout::state_problem(
                if has_state {
                    "ROOT_MANIFEST_MISSING"
                } else {
                    "ROOT_NOT_INITIALIZED"
                },
                "codeclew-docs.yaml",
                if has_state {
                    "root manifest is absent but documentation state or authored directories remain"
                } else {
                    "no documentation root manifest or state was found; use docs init only if a new empty root is intended"
                },
            );
            if !has_state {
                error.code = ErrorCode::InvalidInput;
            }
            return Err(error);
        }
        let manifest: Manifest = read(&manifest_path, MAX_RECORD)?;
        validate_manifest_schema(&manifest)?;
        if !provisional
            .path(".codeclew")?
            .try_exists()
            .map_err(io_error)?
        {
            return Err(invalid(
                "documentation checkout has no local state; run docs init with the existing title, then bind sources and run docs check explicitly",
            ));
        }
        provisional.storage_lease = Some(super::storage::lease(&provisional, exclusive)?);
        super::object_layout::ensure_current(&provisional)?;
        Ok(Self {
            manifest,
            ..provisional
        })
    }

    pub fn path(&self, relative_path: &str) -> Result<PathBuf, ClewError> {
        relative(relative_path)?;
        let mut path = self.root.clone();
        for segment in Path::new(relative_path).components() {
            path.push(segment.as_os_str());
            match fs::symlink_metadata(&path) {
                Ok(m) if m.file_type().is_symlink() => {
                    return Err(invalid(
                        "symlinks are not supported inside the documentation output root",
                    ));
                }
                Ok(_) => {}
                Err(e) if e.kind() == std::io::ErrorKind::NotFound => {}
                Err(e) => return Err(io_error(e)),
            }
        }
        Ok(path)
    }

    /// Frozen history can be inspected from a Git/copy publication closure alone.
    /// Existing local stores retain their strict admission; this fallback never
    /// initializes, repairs or migrates a cache and cannot perform mutations.
    pub(super) fn open_portable(root: &Path) -> Result<Self, ClewError> {
        let mut repo = Self {
            root: root.canonicalize().map_err(io_error)?,
            manifest: Manifest {
                schema: String::new(),
                title: String::new(),
            },
            portable_read_only: true,
            object_database: Default::default(),
            storage_lease: None,
        };
        if repo.path(".codeclew/cache/object-layout.json")?.exists() {
            return Self::open(root);
        }
        repo.manifest = read(&repo.path("codeclew-docs.yaml")?, MAX_RECORD)?;
        validate_manifest_schema(&repo.manifest)?;
        Ok(repo)
    }

    fn writable(&self) -> Result<(), ClewError> {
        if self.portable_read_only {
            return Err(invalid(
                "portable publication checkout is read-only; restore the original local authoring state before mutations",
            ));
        }
        Ok(())
    }

    pub fn lock(&self) -> Result<WriteLock, ClewError> {
        self.lock_writer(false)
    }

    /// Concurrent reads merge delivery receipts under one short critical section.
    /// Wait for its owner instead of failing an otherwise valid immutable read.
    pub(super) fn read_receipt_lock(&self) -> Result<WriteLock, ClewError> {
        self.lock_writer(true)
    }

    fn lock_writer(&self, wait: bool) -> Result<WriteLock, ClewError> {
        self.writable()?;
        fs::create_dir_all(self.path(".codeclew")?).map_err(io_error)?;
        let path = self.path(".codeclew/write.lock")?;
        let file = OpenOptions::new()
            .read(true)
            .write(true)
            .create(true)
            .truncate(false)
            .mode(0o600)
            .custom_flags(libc::O_NOFOLLOW | libc::O_CLOEXEC | libc::O_NONBLOCK)
            .open(path)
            .map_err(io_error)?;
        if !file.metadata().map_err(io_error)?.is_file() {
            return Err(invalid("documentation writer lock is not a regular file"));
        }
        let mode = libc::LOCK_EX | if wait { 0 } else { libc::LOCK_NB };
        if unsafe { libc::flock(file.as_raw_fd(), mode) } != 0 {
            let error = std::io::Error::last_os_error();
            if error.raw_os_error() == Some(libc::EWOULDBLOCK) {
                return Err(ClewError::new(
                    ErrorCode::WwConflict,
                    "documentation writer lock is held by another process",
                ));
            }
            return Err(io_error(error));
        }
        Ok(WriteLock(file))
    }

    /// Serialize dependent read-modify-write operations with the repository lock.
    /// Independent idempotent signals need no global lock. Tempfiles stay on the same filesystem.
    pub fn atomic(&self, relative_path: &str, data: &[u8]) -> Result<(), ClewError> {
        self.writable()?;
        let path = self.path(relative_path)?;
        let parent = path
            .parent()
            .ok_or_else(|| invalid("missing document parent"))?;
        fs::create_dir_all(parent).map_err(io_error)?;
        if path.exists() && fs::read(&path).map_err(io_error)? == data {
            return Ok(());
        }
        let mut temp = tempfile::NamedTempFile::new_in(parent).map_err(io_error)?;
        temp.write_all(data).map_err(io_error)?;
        temp.as_file().sync_all().map_err(io_error)?;
        self.path(relative_path)?;
        temp.persist(&path).map_err(io_error)?;
        fs::File::open(parent)
            .and_then(|f| f.sync_all())
            .map_err(io_error)
    }

    /// Publish a portable immutable unit without replacing a conflicting file.
    /// The repository lock coordinates normal writers; no-clobber also protects
    /// against a concurrent creator outside that lock.
    #[cfg(test)]
    pub(super) fn immutable(&self, relative_path: &str, data: &[u8]) -> Result<(), ClewError> {
        self.writable()?;
        let verify = || -> Result<(), ClewError> {
            let path = self.path(relative_path)?;
            let metadata = fs::symlink_metadata(&path).map_err(io_error)?;
            if !metadata.is_file()
                || metadata.len() != data.len() as u64
                || fs::read(&path).map_err(io_error)? != data
            {
                return Err(invalid(
                    "portable immutable object conflicts with existing bytes",
                ));
            }
            Ok(())
        };
        let path = self.path(relative_path)?;
        if path.exists() {
            return verify();
        }
        let parent = path
            .parent()
            .ok_or_else(|| invalid("missing object parent"))?;
        fs::create_dir_all(parent).map_err(io_error)?;
        let mut temp = tempfile::NamedTempFile::new_in(parent).map_err(io_error)?;
        temp.write_all(data).map_err(io_error)?;
        temp.as_file().sync_all().map_err(io_error)?;
        self.path(relative_path)?;
        match temp.persist_noclobber(&path) {
            Ok(_) => {}
            Err(error) if error.error.kind() == std::io::ErrorKind::AlreadyExists => verify()?,
            Err(error) => return Err(io_error(error)),
        }
        fs::File::open(parent)
            .and_then(|file| file.sync_all())
            .map_err(io_error)
    }

    pub(super) fn records<T: DeserializeOwned>(
        &self,
        directory: &str,
        extension: &str,
    ) -> Result<BTreeMap<String, T>, ClewError> {
        let path = self.path(directory)?;
        let mut result = BTreeMap::new();
        if !path.exists() {
            return Ok(result);
        }
        for entry in fs::read_dir(path).map_err(io_error)? {
            let entry = entry.map_err(io_error)?;
            if entry.path().extension().and_then(|e| e.to_str()) != Some(extension) {
                continue;
            }
            let id = entry
                .path()
                .file_stem()
                .and_then(|s| s.to_str())
                .unwrap_or("")
                .to_owned();
            if !valid_id(&id) || result.len() >= MAX_RECORDS {
                return Err(invalid("invalid or excessive documentation records"));
            }
            let record_path = self.path(&format!("{directory}/{id}.{extension}"))?;
            if directory == "scenarios" && extension == "yaml" && id.ends_with("-states") {
                let value: Value = read(&record_path, MAX_RECORD)?;
                if value.get("schema").and_then(Value::as_str)
                    == Some(super::process_states::SCHEMA)
                {
                    // Only the explicit state-schema type is a sidecar. A
                    // scenario whose ordinary ID ends in `-states` remains a
                    // record, as do records in every other directory.
                    continue;
                }
            }
            let value = read(&record_path, MAX_RECORD).map_err(|mut error| {
                let details = error.details.get_or_insert_with(|| Box::new(json!({})));
                details["recordId"] = json!(id);
                details["recordPath"] = json!(format!("{directory}/{id}.{extension}"));
                error
            })?;
            result.insert(id, value);
        }
        Ok(result)
    }

    pub fn services(&self) -> Result<BTreeMap<String, Service>, ClewError> {
        self.services_with_external_records(&super::external_services::raw_records(self)?)
    }

    pub(super) fn services_with_external_records(
        &self,
        external: &BTreeMap<String, super::external_services::ExternalService>,
    ) -> Result<BTreeMap<String, Service>, ClewError> {
        let rows: BTreeMap<String, Service> = self.records("catalog/services", "json")?;
        for (id, s) in &rows {
            validate_service(s)?;
            if id != &s.id {
                return Err(invalid("service ID and filename disagree"));
            }
            if let Some(origin) = external.get(id)
                && s.external_origin.as_ref() != Some(origin)
            {
                return Err(invalid(
                    "external-service identity collides with a captured service",
                ));
            }
        }
        Ok(rows)
    }
    pub fn interactions(&self) -> Result<BTreeMap<String, Interaction>, ClewError> {
        let rows: BTreeMap<String, Interaction> = self.records("catalog/interactions", "json")?;
        let services = self.services()?;
        for (id, value) in &rows {
            validate_interaction(value, &services)?;
            self.validate_external_interaction(value)?;
            if id != &value.id {
                return Err(invalid("interaction ID and filename disagree"));
            }
        }
        Ok(rows)
    }
    pub fn scenarios(&self) -> Result<BTreeMap<String, Scenario>, ClewError> {
        let rows: BTreeMap<String, Scenario> = self.records("scenarios", "yaml")?;
        let services = self.services()?;
        let interactions = self.interactions()?;
        let external_services = super::external_services::records(self)?
            .into_keys()
            .collect();
        for (id, value) in &rows {
            let fail = |field: &str, reason: &str, constraint: &str| {
                let mut e = super::processes::validation_error(value, field, reason, constraint);
                e.details.as_mut().unwrap()["recordPath"] = json!(format!("scenarios/{id}.yaml"));
                e.details.as_mut().unwrap()["recordId"] = json!(id);
                e
            };
            if !matches!(
                value.schema.as_str(),
                "codeclew-documentation-process/1.0" | "codeclew-documentation-view/1.0"
            ) {
                return Err(fail(
                    "schema",
                    "UNSUPPORTED_SCHEMA",
                    "current process or view schema",
                ));
            }
            if id != &value.id || !valid_id(id) {
                return Err(fail("id", "ID_FILENAME_MISMATCH", id));
            }
            if value.max_depth > 16 {
                return Err(fail("maxDepth", "TRAVERSAL_LIMIT", "at most16"));
            }
            if value.max_nodes == 0 || value.max_nodes > 512 {
                return Err(fail("maxNodes", "TRAVERSAL_LIMIT", "1..=512"));
            }
            super::processes::validate_with_external(value, &services, &external_services)?;
            super::dataflow::validate_definition(value, &services)?;
            endpoint(&value.root, &services)?;
            let mut seen = std::collections::BTreeSet::new();
            for interaction in &value.interactions {
                if !interactions.contains_key(interaction) || !seen.insert(interaction) {
                    return Err(invalid("scenario has a dangling or duplicate interaction"));
                }
            }
        }
        Ok(rows)
    }

    pub fn input_digest(&self) -> Result<String, ClewError> {
        digest(&self.inputs()?)
    }

    pub fn inputs(&self) -> Result<RepositoryInputs, ClewError> {
        self.validated_inputs().map_err(|mut error| {
            let details = error.details.get_or_insert_with(|| Box::new(json!({})));
            details["validationScope"] = json!("GLOBAL_DOCUMENTATION_INPUTS");
            details["inputDigestStatus"] = json!("UNAVAILABLE");
            details["nextAction"] = json!("Repair the named authored input without deleting Work, proposals or latest-check. Service selection does not bypass global declaration integrity; no capture is needed to diagnose this failure.");
            error
        })
    }

    fn validated_inputs(&self) -> Result<RepositoryInputs, ClewError> {
        self.ensure_manifest_current()?;
        // Parse independently authored files without rewriting their bytes/comments.
        let scenarios = self.scenarios()?;
        Ok(RepositoryInputs {
            manifest: self.manifest.clone(),
            services: self.services()?,
            external_services: super::external_services::records(self)?,
            library_bindings: super::library_bindings::records(self)?,
            interactions: self.interactions()?,
            process_states: super::process_states::records(self, &scenarios)?,
            scenarios,
            entities: super::entities::records(self)?,
            notes: super::notes::snapshot(self)?,
            evidence_expectations: super::evidence_package::policies(self)?,
            update_policies: super::updates::policies(self)?,
            update_state: super::updates::state(self)?,
        })
    }

    /// Repository instances capture the parsed manifest at open time. Reject
    /// use of an old instance after a meaningful manifest edit so identity and
    /// rendering cannot disagree about the title.
    fn ensure_manifest_current(&self) -> Result<(), ClewError> {
        let current: Manifest = read(&self.path("codeclew-docs.yaml")?, MAX_RECORD)?;
        if current != self.manifest {
            return Err(ClewError::new(
                ErrorCode::WwConflict,
                "documentation manifest changed since this repository was opened; reopen the repository",
            ));
        }
        Ok(())
    }

    pub fn put<T: Serialize>(
        &self,
        path: &str,
        value: &T,
        expected: Option<&str>,
    ) -> Result<Value, ClewError> {
        let lock = self.lock()?;
        self.put_locked(&lock, path, value, expected)
    }

    pub(super) fn put_locked<T: Serialize>(
        &self,
        _lock: &WriteLock,
        path: &str,
        value: &T,
        expected: Option<&str>,
    ) -> Result<Value, ClewError> {
        let current = self.input_digest()?;
        let data = bytes(value)?;
        let target = self.path(path)?;
        let same = target.exists() && fs::read(&target).map_err(io_error)? == data;
        if same {
            return Ok(
                json!({"schema":"codeclew-docs-write/1.0","status":"CURRENT","inputDigest":current}),
            );
        }
        if expected != Some(current.as_str()) {
            let mut error = ClewError::new(
                ErrorCode::WwConflict,
                "documentation input digest changed or is required; reload and reconcile the catalogue before retrying",
            );
            error.details = Some(Box::new(
                json!({"reason":if expected.is_none(){"EXPECTED_INPUT_DIGEST_REQUIRED"}else{"STALE_INPUT_DIGEST"},
                "currentInputDigest":current,"expectedInputDigest":expected,
                "nextAction":"Reload the current catalogue, reconcile your intended edit, then explicitly retry with that inputDigest. Do not automatically retry or overwrite."}),
            ));
            return Err(error);
        }
        self.atomic(path, &data)?;
        Ok(
            json!({"schema":"codeclew-docs-write/1.0","status":"SAVED","inputDigest":self.input_digest()?}),
        )
    }

    pub fn service_add(
        &self,
        mut value: Service,
        expected: Option<&str>,
    ) -> Result<Value, ClewError> {
        validate_service(&value)?;
        let lock = self.lock()?;
        let mut external = super::external_services::raw_records(self)?;
        let services = self.services_with_external_records(&external)?;
        let origin = if let Some(old) = services.get(&value.id) {
            if old.repository_id != value.repository_id
                || (old.external_origin.is_some()
                    && (old.repository != value.repository || old.target_ref != value.target_ref))
            {
                return Err(invalid(
                    "repository identity migration requires an explicit new service record",
                ));
            }
            old.external_origin.clone()
        } else {
            external.remove(&value.id)
        };
        if value.external_origin.is_some() && value.external_origin != origin {
            return Err(invalid(
                "externalOrigin must match the retained promotion declaration",
            ));
        }
        value.external_origin = origin;
        super::external_services::validate_promotion(&value)?;
        let mut result = self.put_locked(
            &lock,
            &format!("catalog/services/{}.json", value.id),
            &value,
            expected,
        )?;
        result["sections"] = json!(super::sections::records(&value.id, None));
        Ok(result)
    }
    fn validate_external_interaction(&self, value: &Interaction) -> Result<(), ClewError> {
        if let Some(id) = &value.external_service
            && (!value.external
                || &value.to.service != id
                || (!super::external_services::records(self)?.contains_key(id)
                    && self
                        .services()?
                        .get(id)
                        .is_none_or(|s| s.external_origin.is_none())))
        {
            return Err(invalid(
                "interaction externalService must name a registered external destination matching to.service",
            ));
        }
        Ok(())
    }
    pub fn interaction_put(
        &self,
        value: Interaction,
        expected: Option<&str>,
    ) -> Result<Value, ClewError> {
        validate_interaction(&value, &self.services()?)?;
        self.validate_external_interaction(&value)?;
        self.put(
            &format!("catalog/interactions/{}.json", value.id),
            &value,
            expected,
        )
    }
    pub fn interaction_remove(&self, id: &str, expected: &str) -> Result<Value, ClewError> {
        if !valid_id(id) {
            return Err(invalid("invalid interaction ID"));
        }
        let _lock = self.lock()?;
        if self.input_digest()? != expected {
            return Err(ClewError::new(
                ErrorCode::WwConflict,
                "documentation input digest changed",
            ));
        }
        if self
            .scenarios()?
            .values()
            .any(|s| s.interactions.iter().any(|i| i == id))
        {
            return Err(invalid(
                "interaction is referenced by a scenario; update that scenario first",
            ));
        }
        let path = self.path(&format!("catalog/interactions/{id}.json"))?;
        if path.exists() {
            fs::remove_file(path).map_err(io_error)?;
        }
        Ok(
            json!({"schema":"codeclew-docs-write/1.0","status":"REMOVED","inputDigest":self.input_digest()?}),
        )
    }
}

fn validate_manifest_schema(manifest: &Manifest) -> Result<(), ClewError> {
    if manifest.schema != format!("codeclew-documentation/{VERSION}") {
        let legacy = manifest.schema == "codeclew-documentation/1.0";
        let reason = if legacy {
            "LEGACY_ROOT_SCHEMA"
        } else {
            "ROOT_SCHEMA_UNSUPPORTED"
        };
        let mut error = super::object_layout::state_problem(
            reason,
            "codeclew-docs.yaml",
            if legacy {
                "DOCS_REINDEX_REQUIRED: known legacy manifest; preserve it and use a separate fresh root for explicit reindexing; this is not lost-snapshot recovery"
            } else {
                "unsupported root manifest schema; its storage layout cannot be inferred"
            },
        );
        error.code = ErrorCode::InvalidInput;
        return Err(error);
    }
    Ok(())
}

pub fn validate_service(s: &Service) -> Result<(), ClewError> {
    super::modules::validate(s)?;
    super::external_services::validate_promotion(s)?;
    if s.schema != "codeclew-documentation-service/1.0"
        || !valid_id(&s.id)
        || !valid_id(&s.repository_id)
        || s.title.trim().is_empty()
        || !(safe_url(&s.repository) || super::source_links::safe_ssh_repository(&s.repository))
        || s.target_ref.is_empty()
        || s.target_ref.starts_with('-')
    {
        return Err(invalid(
            "invalid service identity, credential-free repository URL, or revision selector",
        ));
    }
    let supported = match s.language.as_str() {
        "java" => matches!(
            s.profile.as_str(),
            "java-17plus-maven-read-only"
                | "java-17plus-gradle-read-only"
                | "java-17plus-maven-writable-then-seal"
        ),
        "csharp" => s.profile == "csharp-dotnet-msbuild-read-only",
        "typescript" => s.profile == "typescript-5-project-read-only",
        "rust" => s.profile == "rust-syntax",
        "kotlin" => matches!(
            s.profile.as_str(),
            "kotlin-jvm-maven-analysis"
                | "kotlin-jvm-gradle-analysis"
                | "kotlin-2.3.0-maven-single"
                | "kotlin-2.4.0-gradle-single"
                | "kotlin-2.4.10-gradle-single"
        ),
        _ => false,
    };
    let source_profile = s.profile == "source-syntax"
        && matches!(
            s.language.as_str(),
            "python" | "java" | "kotlin" | "typescript"
        );
    if source_profile {
        let config = s
            .source
            .as_ref()
            .ok_or_else(|| invalid("source-syntax requires source roots and dialect"))?;
        if config.roots.is_empty() || config.roots.len() > 64 || config.dialect.trim().is_empty() {
            return Err(invalid(
                "source roots and dialect must be bounded and nonempty",
            ));
        }
        if config.generated_inputs.len() > 64 {
            return Err(invalid("select at most 64 generated inputs"));
        }
        let mut paths = std::collections::BTreeSet::new();
        for input in &config.generated_inputs {
            relative(&input.path)?;
            if !paths.insert(&input.path)
                || input.origin.trim().is_empty()
                || input.origin.len() > 1024
            {
                return Err(invalid(
                    "generated input paths must be unique and origins bounded and nonempty",
                ));
            }
        }
        for root in &config.roots {
            if root != "." {
                relative(root)?;
            }
        }
    } else if s.source.is_some() {
        return Err(invalid(
            "source configuration requires the source-syntax profile",
        ));
    }
    if !source_profile {
        if !supported {
            return Err(ClewError::new(
                ErrorCode::UnsupportedLanguage,
                "durable documentation requires an admitted Java/Kotlin JVM, C# .NET SDK, TypeScript project or Rust syntax analysis profile",
            ));
        }
        // Explicit compilation selection: duplicates and empty selectors are
        // rejected so one scope cannot multiply work or create ambiguous
        // authority.
        let compilations = s.effective_compilations();
        if compilations.is_empty() {
            return Err(invalid(
                "service requires at least one compilation selector",
            ));
        }
        if compilations.len() > crate::limits::MAX_SELECTED_COMPILATIONS {
            return Err(invalid(format!(
                "at most {} compilation selectors may be selected",
                crate::limits::MAX_SELECTED_COMPILATIONS
            )));
        }
        let mut seen = std::collections::BTreeSet::new();
        for selector in &compilations {
            if selector.is_empty() {
                return Err(invalid("a compilation selector must not be empty"));
            }
            if !seen.insert(selector) {
                return Err(invalid("a compilation selector must not be duplicated"));
            }
        }
    }
    if s.contract_files.len() > 128 {
        return Err(invalid("at most 128 contract files may be selected"));
    }
    for file in &s.contract_files {
        relative(file)?;
    }
    if s.annotation_processor_paths.len() > 32 {
        return Err(invalid(
            "at most 32 annotation processor paths may be selected",
        ));
    }
    for coordinate in &s.annotation_processor_paths {
        let parts = coordinate.split(':').collect::<Vec<_>>();
        if parts.len() != 3
            || parts.iter().any(|part| part.is_empty())
            || coordinate.contains('/')
            || coordinate.contains('\\')
        {
            return Err(invalid(
                "annotation processor path must be a Maven coordinate group:artifact:version",
            ));
        }
    }
    if let Some(web) = &s.source_web {
        web.validate().map_err(invalid)?;
    }
    if let Some(template) = &s.source_link_template
        && (!safe_url(template)
            || !["{revision}", "{file}"]
                .iter()
                .all(|token| template.contains(token)))
    {
        return Err(invalid(
            "source link template requires HTTPS, {revision} and {file}, without credentials or query strings",
        ));
    }
    Ok(())
}

pub fn endpoint(e: &Endpoint, services: &BTreeMap<String, Service>) -> Result<(), ClewError> {
    if !services.contains_key(&e.service) {
        return Err(invalid("endpoint refers to an unregistered service"));
    }
    if let Some(s) = &e.selector
        && (s.language != services[&e.service].language
            || s.owner.is_empty()
            || s.name.is_empty()
            || s.scope
                .as_ref()
                .is_some_and(|scope| scope.len() > 1024 || scope.chars().any(char::is_control))
            || s.parameter_types.as_ref().is_some_and(|p| p.len() > 64))
    {
        return Err(invalid("endpoint selector is incomplete or unsupported"));
    }
    if e.call_site.as_ref().is_some_and(|c| {
        c.ordinal.is_some_and(|i| i > 4096)
            || if let Some(id) = &c.observation {
                id.is_empty()
                    || id.len() > 512
                    || id.chars().any(char::is_control)
                    || !c.target.is_empty()
                    || c.ordinal.is_some()
            } else {
                c.target.is_empty()
            }
    }) {
        return Err(invalid("invalid call-site selector"));
    }
    Ok(())
}

pub(super) fn validate_interaction(
    i: &Interaction,
    services: &BTreeMap<String, Service>,
) -> Result<(), ClewError> {
    if [&i.transport.message_key, &i.transport.purpose]
        .into_iter()
        .flatten()
        .any(|text| text.trim().is_empty() || text.len() > 2048)
    {
        return Err(invalid("declared topic key or purpose is invalid"));
    }
    if i.schema != "codeclew-documentation-interaction/1.0"
        || !valid_id(&i.id)
        || i.title.trim().is_empty()
        || !matches!(
            i.declaration.origin.as_str(),
            "human" | "agent-proposal" | "imported"
        )
        || i.declaration.rationale.trim().is_empty()
        || !matches!(i.transport.kind.as_str(), "http" | "kafka" | "logical")
    {
        return Err(invalid(
            "invalid interaction identity, declaration origin, or unsupported transport",
        ));
    }
    endpoint(&i.from, services)?;
    // A logical boundary names an API/SDK or storage call without inventing its
    // physical transport, receiver implementation, HTTP contract or durability.
    if i.transport.kind == "logical"
        && (!i.external
            || i.external_service.is_none()
            || i.transport.topic.is_some()
            || i.transport.method.is_some()
            || i.transport.path.is_some()
            || !i.addresses.is_empty()
            || i.contract_reference.is_some())
    {
        return Err(invalid(
            "logical calls require a registered external destination and no HTTP, topic, address or wire-contract claims",
        ));
    }
    if i.external {
        if !valid_id(&i.to.service) || i.to.selector.is_some() || i.to.call_site.is_some() {
            return Err(invalid(
                "external interactions require a destination service identity without a source selector or callSite",
            ));
        }
    } else {
        endpoint(&i.to, services)?;
    }
    if i.addresses.len() > 16
        || i.addresses.iter().any(|address| {
            let authority = address
                .url
                .split_once("://")
                .filter(|(scheme, _)| {
                    scheme.eq_ignore_ascii_case("http") || scheme.eq_ignore_ascii_case("https")
                })
                .map(|(_, rest)| rest.split(['/', '?', '#']).next().unwrap_or(""));
            address.url.len() > 2048
                || address
                    .url
                    .chars()
                    .any(|c| c.is_control() || c.is_whitespace())
                || authority.is_none_or(|host| host.is_empty() || host.contains('@'))
                || address.environment.as_ref().is_some_and(|environment| {
                    environment.trim().is_empty()
                        || environment.len() > 256
                        || environment.chars().any(char::is_control)
                })
                || address.source.trim().is_empty()
                || address.source.len() > 2048
                || address.source.chars().any(char::is_control)
        })
    {
        return Err(invalid(
            "interaction addresses require bounded HTTP(S) URLs without credentials and a source; optional environments must be nonempty; at most 16 addresses",
        ));
    }
    if i.contract_reference.as_ref().is_some_and(|reference| {
        reference.trim().is_empty()
            || reference.len() > 512
            || reference.chars().any(char::is_control)
    }) {
        return Err(invalid(
            "contractReference must be a bounded exact saved contract operation ID",
        ));
    }
    if i.from.service == i.to.service {
        return Err(invalid("an interaction must connect two distinct services"));
    }
    if (i.transport.kind == "kafka"
        && (i.transport.method.is_some()
            || i.transport.path.is_some()
            || i.transport.topic.as_ref().is_none_or(|topic| {
                topic.is_empty() || topic.len() > 249 || topic.contains(['\n', '\r'])
            })))
        || (i.transport.kind == "http" && i.transport.topic.is_some())
    {
        return Err(invalid(
            "Kafka interactions require a bounded topic and no HTTP fields; HTTP interactions have no topic",
        ));
    }
    if i.transport.method.as_ref().is_some_and(|m| {
        !matches!(
            m.as_str(),
            "GET" | "POST" | "PUT" | "PATCH" | "DELETE" | "HEAD" | "OPTIONS"
        )
    }) || i
        .transport
        .path
        .as_ref()
        .is_some_and(|p| !p.starts_with('/') || p.contains(['\n', '\r']))
    {
        return Err(invalid("invalid HTTP method/path declaration"));
    }
    Ok(())
}

#[cfg(test)]
mod tests {
    use super::*;
    fn service(id: &str) -> Service {
        Service {
            schema: "codeclew-documentation-service/1.0".into(),
            id: id.into(),
            title: id.into(),
            repository_id: id.into(),
            repository: format!("https://example.invalid/{id}"),
            language: "java".into(),
            profile: "java-17plus-maven-read-only".into(),
            source: None,
            modules: None,
            compilations: vec![":/main".into()],
            target_ref: "main".into(),
            source_link_template: None,
            source_web: None,
            contract_files: vec![],
            annotation_processor_paths: vec![],
            external_origin: None,
        }
    }
    fn scenario(id: &str, service_id: &str) -> Scenario {
        serde_json::from_value(serde_json::json!({
            "schema":"codeclew-documentation-process/1.0",
            "id":id,"title":id,"summary":"A bounded process declaration",
            "root":{"service":service_id},"interactions":[],"maxDepth":4,"maxNodes":64,
            "process":{"scope":id,"participants":[service_id],"objects":[],
                "trigger":"request","outcomes":["complete"],"linkedSubviews":[]}
        }))
        .unwrap()
    }
    fn setup() -> (tempfile::TempDir, Repository) {
        let t = tempfile::tempdir().unwrap();
        Repository::init(t.path(), "Architecture").unwrap();
        let r = Repository::open(t.path()).unwrap();
        (t, r)
    }

    #[test]
    fn docs_state_process_diagnostics_are_specific_and_external_actors_remain_legal() {
        let services = BTreeMap::from([("orders".into(), service("orders"))]);
        let external = std::collections::BTreeSet::from(["remote".into()]);
        let mut valid = scenario("checkout", "orders");
        valid
            .process
            .as_mut()
            .unwrap()
            .participants
            .push("remote".into());
        super::super::processes::validate_with_external(&valid, &services, &external).unwrap();
        for (field, reason, change) in [
            ("process.scope", "REQUIRED_TEXT", 0),
            ("process.outcomes", "ITEM_COUNT", 1),
            ("process.participants[2]", "UNKNOWN_PARTICIPANT", 2),
            ("process.participants[2]", "DUPLICATE_ID", 3),
            ("process.linkedSubviews[0]", "INVALID_ID", 4),
            ("root.service", "ROOT_NOT_CAPTURED", 5),
        ] {
            let mut value = valid.clone();
            let p = value.process.as_mut().unwrap();
            match change {
                0 => p.scope.clear(),
                1 => p.outcomes.clear(),
                2 => p.participants.push("unknown".into()),
                3 => p.participants.push("remote".into()),
                4 => p.linked_subviews.push("../bad".into()),
                _ => value.root.service = "remote".into(),
            };
            let error =
                super::super::processes::validate_with_external(&value, &services, &external)
                    .unwrap_err();
            let d = error.details.unwrap();
            assert_eq!(d["recordId"], "checkout");
            assert_eq!(d["recordPath"], "scenarios/checkout.yaml");
            assert_eq!(d["field"], field);
            assert_eq!(d["reason"], reason);
        }
    }

    #[test]
    fn docs_state_selected_service_reports_invalid_global_scenario_before_acquisition() {
        let (_temp, repo) = setup();
        for id in ["orders", "billing"] {
            repo.service_add(service(id), Some(&repo.input_digest().unwrap()))
                .unwrap();
        }
        let mut invalid = scenario("billing-flow", "billing");
        invalid
            .process
            .as_mut()
            .unwrap()
            .participants
            .push("unknown".into());
        repo.atomic("scenarios/billing-flow.yaml", &bytes(&invalid).unwrap())
            .unwrap();
        let error = super::super::check::run_selected(
            &repo,
            &std::collections::BTreeSet::from(["orders".into()]),
        )
        .unwrap_err();
        let d = error.details.unwrap();
        assert_eq!(d["recordId"], "billing-flow");
        assert_eq!(d["reason"], "UNKNOWN_PARTICIPANT");
        assert_eq!(d["validationScope"], "GLOBAL_DOCUMENTATION_INPUTS");
        assert_eq!(d["inputDigestStatus"], "UNAVAILABLE");
        assert!(d.get("inputDigest").is_none());
    }

    #[test]
    fn docs_state_missing_schema_field_retains_record_and_global_identity() {
        let (_temp, repo) = setup();
        repo.service_add(service("orders"), Some(&repo.input_digest().unwrap()))
            .unwrap();
        let mut value = serde_json::to_value(scenario("checkout", "orders")).unwrap();
        value["process"].as_object_mut().unwrap().remove("scope");
        repo.atomic("scenarios/checkout.yaml", &bytes(&value).unwrap())
            .unwrap();
        let error = super::super::check::run_selected(
            &repo,
            &std::collections::BTreeSet::from(["orders".into()]),
        )
        .unwrap_err();
        let d = error.details.unwrap();
        assert_eq!(d["reason"], "MISSING_REQUIRED_FIELD");
        assert_eq!(d["field"], "process.scope");
        assert_eq!(d["recordPath"], "scenarios/checkout.yaml");
        assert_eq!(d["inputDigestStatus"], "UNAVAILABLE");
    }

    #[test]
    fn docs_state_regular_input_keeps_symlink_and_nonregular_guards() {
        use std::os::unix::fs::symlink;
        let temp = tempfile::tempdir().unwrap();
        let file = temp.path().join("record.json");
        fs::write(&file, b"true").unwrap();
        assert_eq!(read::<Value>(&file, 4).unwrap(), json!(true));
        assert!(read::<Value>(&file, 3).is_err());
        let link = temp.path().join("link.json");
        symlink(&file, &link).unwrap();
        assert!(read::<Value>(&link, 16).is_err());
        assert!(read::<Value>(temp.path(), 16).is_err());
    }

    #[test]
    fn docs_state_cas_chains_current_and_stale_writes_without_mutation() {
        let (_temp, repo) = setup();
        let initial = repo.input_digest().unwrap();
        let first = repo.service_add(service("orders"), Some(&initial)).unwrap();
        let d1 = first["inputDigest"].as_str().unwrap();
        let second = repo.service_add(service("billing"), Some(d1)).unwrap();
        let d2 = second["inputDigest"].as_str().unwrap();
        assert_ne!(d1, d2);
        let current = repo.service_add(service("billing"), Some(d1)).unwrap();
        assert_eq!(current["status"], "CURRENT");
        assert_eq!(current["inputDigest"], d2);
        for expected in [Some(d1), None] {
            let err = repo
                .service_add(service("warehouse"), expected)
                .unwrap_err();
            assert_eq!(err.code, ErrorCode::WwConflict);
            assert_eq!(err.details.unwrap()["currentInputDigest"], d2);
            assert_eq!(repo.input_digest().unwrap(), d2);
            assert!(
                !repo
                    .path("catalog/services/warehouse.json")
                    .unwrap()
                    .exists()
            );
        }
    }

    #[test]
    fn docs_state_concurrent_cas_writers_do_not_overwrite_each_other() {
        let (temp, repo) = setup();
        let initial = repo.input_digest().unwrap();
        let barrier = std::sync::Arc::new(std::sync::Barrier::new(3));
        let threads: Vec<_> = ["orders", "billing"]
            .into_iter()
            .map(|id| {
                let root = temp.path().to_owned();
                let expected = initial.clone();
                let b = barrier.clone();
                std::thread::spawn(move || {
                    let r = Repository::open(&root).unwrap();
                    b.wait();
                    r.service_add(service(id), Some(&expected))
                })
            })
            .collect();
        barrier.wait();
        let results: Vec<_> = threads.into_iter().map(|t| t.join().unwrap()).collect();
        assert_eq!(results.iter().filter(|r| r.is_ok()).count(), 1);
        assert_eq!(
            results
                .iter()
                .filter(|r| r.as_ref().is_err_and(|e| e.code == ErrorCode::WwConflict))
                .count(),
            1
        );
        assert_eq!(repo.services().unwrap().len(), 1);
    }

    #[test]
    fn docs_state_stdin_is_bounded_and_parses_one_closed_record() {
        use std::io::Cursor;
        #[derive(Debug, serde::Deserialize)]
        #[serde(deny_unknown_fields)]
        struct Record {
            ok: bool,
        }
        for data in [b"{\"ok\":true}".as_slice(), b"ok: true\n".as_slice()] {
            assert!(
                read_authored_stream::<Record>(Cursor::new(data), 32)
                    .unwrap()
                    .ok
            );
        }
        for data in [b"".as_slice(), b" \n", b"{broken", b"{\"unknown\":true}"] {
            assert!(read_authored_stream::<Record>(Cursor::new(data), 32).is_err());
        }
        let mut exact = b"{\"ok\":true}".to_vec();
        exact.resize(16, b' ');
        assert!(
            read_authored_stream::<Record>(Cursor::new(&exact), 16)
                .unwrap()
                .ok
        );
        exact.push(b' ');
        let mut cursor = Cursor::new(exact);
        assert!(read_authored_stream::<Record>(&mut cursor, 16).is_err());
        assert_eq!(cursor.position(), 17);
        let mut long = Cursor::new(vec![b' '; 1000]);
        assert!(read_authored_stream::<Record>(&mut long, 16).is_err());
        assert_eq!(long.position(), 17);
    }

    #[test]
    fn write_lock_subprocess_holder() {
        let (Some(root), Some(ready)) = (
            std::env::var_os("CODECLEW_DOCS_LOCK_ROOT"),
            std::env::var_os("CODECLEW_DOCS_LOCK_READY"),
        ) else {
            return;
        };
        let repo = Repository::open(Path::new(&root)).unwrap();
        let _lock = repo.lock().unwrap();
        fs::write(ready, b"locked").unwrap();
        loop {
            std::thread::sleep(std::time::Duration::from_secs(60));
        }
    }

    #[test]
    fn repository_write_lock_recovers_after_holder_is_killed_without_replacing_inode() {
        use std::os::unix::fs::MetadataExt;
        use std::process::{Command, Stdio};
        use std::time::{Duration, Instant};

        let (root, repo) = setup();
        let ready = root.path().join("lock-ready");
        let mut child = Command::new(std::env::current_exe().unwrap())
            .arg("write_lock_subprocess_holder")
            .env("CODECLEW_DOCS_LOCK_ROOT", root.path())
            .env("CODECLEW_DOCS_LOCK_READY", &ready)
            .stdout(Stdio::null())
            .stderr(Stdio::null())
            .spawn()
            .unwrap();
        let deadline = Instant::now() + Duration::from_secs(5);
        while !ready.exists() && Instant::now() < deadline {
            std::thread::sleep(Duration::from_millis(10));
        }
        if !ready.exists() {
            let _ = child.kill();
            let _ = child.wait();
            panic!("child did not acquire the documentation writer lock");
        }

        let lock_path = repo.root.join(".codeclew/write.lock");
        let initial_metadata = fs::metadata(&lock_path).unwrap();
        let conflict = repo.lock().err().unwrap();
        assert_eq!(conflict.code, ErrorCode::WwConflict);

        child.kill().unwrap();
        assert!(!child.wait().unwrap().success());

        let successor = repo.lock().unwrap();
        let successor_metadata = fs::metadata(&lock_path).unwrap();
        assert_eq!(successor_metadata.dev(), initial_metadata.dev());
        assert_eq!(successor_metadata.ino(), initial_metadata.ino());
        let third_conflict = repo.lock().err().unwrap();
        assert_eq!(third_conflict.code, ErrorCode::WwConflict);

        drop(successor);
        let after_release = repo.lock().unwrap();
        let final_metadata = fs::metadata(&lock_path).unwrap();
        assert_eq!(final_metadata.dev(), initial_metadata.dev());
        assert_eq!(final_metadata.ino(), initial_metadata.ino());
        drop(after_release);
    }

    #[test]
    fn repository_write_lock_rejects_symlinks_and_nonregular_files() {
        use std::ffi::CString;
        use std::os::unix::ffi::OsStrExt;
        use std::os::unix::fs::FileTypeExt;

        let (root, repo) = setup();
        let lock_path = repo.root.join(".codeclew/write.lock");
        // Replace the idle lock inode created during setup with hostile file types.
        fs::remove_file(&lock_path).unwrap();
        let target = root.path().join("outside-lock-target");
        fs::write(&target, b"untouched").unwrap();
        std::os::unix::fs::symlink(&target, &lock_path).unwrap();
        let symlink_error = repo.lock().err().unwrap();
        assert_eq!(symlink_error.code, ErrorCode::InvalidInput);
        assert!(
            fs::symlink_metadata(&lock_path)
                .unwrap()
                .file_type()
                .is_symlink()
        );
        assert_eq!(fs::read(target).unwrap(), b"untouched");

        fs::remove_file(&lock_path).unwrap();
        let lock_path_c = CString::new(lock_path.as_os_str().as_bytes()).unwrap();
        assert_eq!(unsafe { libc::mkfifo(lock_path_c.as_ptr(), 0o600) }, 0);
        let fifo_error = repo.lock().err().unwrap();
        assert_eq!(fifo_error.code, ErrorCode::InvalidInput);
        assert!(
            fs::symlink_metadata(&lock_path)
                .unwrap()
                .file_type()
                .is_fifo()
        );
    }

    #[test]
    fn records_skip_only_actual_state_sidecars_and_preserve_suffix_ids() {
        let (_t, r) = setup();
        let dir = r.root.join("scenarios");
        fs::create_dir_all(&dir).unwrap();
        fs::write(dir.join("task.yaml"), "kind: record").unwrap();
        fs::write(
            dir.join("task-states.yaml"),
            "schema: codeclew-documentation-process-states/1.0",
        )
        .unwrap();
        fs::write(
            dir.join("order-states.yaml"),
            r#"{"schema":"ordinary-scenario","id":"order-states"}"#,
        )
        .unwrap();
        let rows: BTreeMap<String, serde_json::Value> = r.records("scenarios", "yaml").unwrap();
        assert_eq!(rows.len(), 2);
        assert!(rows.contains_key("task"));
        assert!(rows.contains_key("order-states"));
        assert!(!rows.contains_key("task-states"));

        let services = r.root.join("catalog/services");
        fs::create_dir_all(&services).unwrap();
        fs::write(
            services.join("orders-states.json"),
            r#"{"id":"orders-states"}"#,
        )
        .unwrap();
        let rows: BTreeMap<String, serde_json::Value> =
            r.records("catalog/services", "json").unwrap();
        assert!(rows.contains_key("orders-states"));
    }

    #[test]
    fn empty_process_state_field_is_omitted_from_legacy_input_serialization() {
        let (_t, r) = setup();
        let inputs = r.inputs().unwrap();
        let encoded = crate::canonical::bytes(&inputs).unwrap();
        let value: serde_json::Value = serde_json::from_slice(&encoded).unwrap();
        assert!(value.get("processStates").is_none());
    }

    #[test]
    fn repository_inputs_capture_and_validate_belonging_state_sidecars() {
        let (_t, r) = setup();
        r.service_add(service("orders"), Some(&r.input_digest().unwrap()))
            .unwrap();
        r.atomic(
            "scenarios/checkout.yaml",
            &crate::canonical::bytes(&scenario("checkout", "orders")).unwrap(),
        )
        .unwrap();
        // A scenario named `order-states` is an ordinary process declaration,
        // even when `order.yaml` also exists. Its own sidecar has the doubled
        // suffix `order-states-states.yaml`.
        for id in ["order", "order-states"] {
            r.atomic(
                &format!("scenarios/{id}.yaml"),
                &crate::canonical::bytes(&scenario(id, "orders")).unwrap(),
            )
            .unwrap();
        }
        let order_states = "schema: codeclew-documentation-process-states/1.0\nid: order-states\ntitle: Order lifecycle\ninitial: NEW\nfinal: [DONE]\nstates:\n  NEW: waiting\n  DONE: finished\ntransitions: []\n";
        r.atomic(
            "scenarios/order-states-states.yaml",
            order_states.as_bytes(),
        )
        .unwrap();
        let before = r.input_digest().unwrap();
        let valid = "schema: codeclew-documentation-process-states/1.0\nid: checkout\ntitle: Checkout lifecycle\ninitial: NEW\nfinal: [DONE]\nstates:\n  NEW: waiting\n  DONE: finished\ntransitions: []\n";
        r.atomic("scenarios/checkout-states.yaml", valid.as_bytes())
            .unwrap();
        let inputs = r.inputs().unwrap();
        assert_eq!(inputs.process_states["checkout"].initial, "NEW");
        assert!(inputs.scenarios.contains_key("order"));
        assert!(inputs.scenarios.contains_key("order-states"));
        assert!(!inputs.process_states.contains_key("order"));
        assert_eq!(inputs.process_states["order-states"].initial, "NEW");
        assert_ne!(digest(&inputs).unwrap(), before);

        let invalid_sidecar = valid.replace("initial: NEW", "initial: UNDECLARED");
        r.atomic("scenarios/checkout-states.yaml", invalid_sidecar.as_bytes())
            .unwrap();
        assert!(r.inputs().is_err());
    }
    #[test]
    fn initialization_delivers_first_document_starter_and_preserves_edited_copy() {
        let temporary = tempfile::tempdir().unwrap();
        let root = temporary.path().join("architecture with owner's notes");
        let initialized = Repository::init(&root, "Architecture").unwrap();
        let script = initialized["firstDocument"].as_str().unwrap();
        assert!(Path::new(script).is_absolute());
        let command = initialized["nextAction"]
            .as_str()
            .unwrap()
            .strip_prefix("Run ")
            .unwrap()
            .strip_suffix(" to prepare a source-bound first overview without model calls.")
            .unwrap();
        let help = std::process::Command::new("sh")
            .args(["-c", command])
            .current_dir(temporary.path())
            .output()
            .unwrap();
        assert!(help.status.success(), "{:?}", help);
        assert!(fs::read_to_string(script).unwrap().contains("def main():"));
        assert!(Path::new(initialized["help"].as_str().unwrap()).is_file());
        assert!(
            fs::read_to_string(root.join("AGENTS.md"))
                .unwrap()
                .contains("docs/help.html#markdown-renderer")
        );
        let help_path = root.join("docs/help.html");
        assert_eq!(
            initialized["rendererGuide"].as_str(),
            initialized["help"].as_str()
        );
        assert!(!root.join("docs/index.html").exists());
        assert!(!root.join(".local-tools").exists());
        assert!(!root.join(".agents").exists());
        fs::write(script, "My customized starter\n").unwrap();
        fs::write(&help_path, "My renderer instructions\n").unwrap();
        fs::write(root.join("docs/index.html"), "My authored page\n").unwrap();
        Repository::init(&root, "Architecture").unwrap();
        assert_eq!(
            fs::read_to_string(script).unwrap(),
            "My customized starter\n"
        );
        assert_eq!(
            fs::read_to_string(help_path).unwrap(),
            "My renderer instructions\n"
        );
        assert_eq!(
            fs::read_to_string(root.join("docs/index.html")).unwrap(),
            "My authored page\n"
        );
    }

    #[test]
    fn initialization_links_to_current_renderer_help_on_an_existing_root() {
        let temporary = tempfile::tempdir().unwrap();
        let root = temporary.path();
        Repository::init(root, "Legacy docs").unwrap();
        let old_files = [
            ("AGENTS.md", "Owner instructions\n"),
            ("docs/help.html", "<h1>Earlier help</h1>\n"),
            ("docs/help.codeclew.html", "<h1>My own preview guide</h1>\n"),
            ("examples/first-document.py", "# Owner starter\n"),
            ("docs/index.html", "<h1>My authored page</h1>\n"),
        ];
        for (file, contents) in old_files {
            fs::write(root.join(file), contents).unwrap();
        }

        let initialized = Repository::init(root, "Legacy docs").unwrap();
        let guide = root.join("docs/help.codeclew-2.html");
        assert_eq!(
            Path::new(initialized["rendererGuide"].as_str().unwrap()),
            guide.canonicalize().unwrap()
        );
        assert_eq!(fs::read_to_string(guide).unwrap(), DOCS_HELP);
        assert!(
            fs::read_to_string(root.join("AGENTS.codeclew-docs.md"))
                .unwrap()
                .contains("docs/help.codeclew-2.html#markdown-renderer")
        );
        assert_eq!(
            Repository::init(root, "Legacy docs").unwrap()["rendererGuide"],
            initialized["rendererGuide"]
        );
        for (file, contents) in old_files {
            assert_eq!(fs::read_to_string(root.join(file)).unwrap(), contents);
        }
    }

    #[test]
    fn current_git_clone_initializes_local_state_and_binds_without_changing_declarations() {
        let temporary = tempfile::tempdir().unwrap();
        let source = temporary.path().join("source");
        let original = temporary.path().join("docs-original");
        let cloned = temporary.path().join("docs-clone");
        fs::create_dir_all(source.join("src")).unwrap();
        let git = |path: &Path, args: &[&str]| {
            let output = std::process::Command::new("git")
                .current_dir(path)
                .args([
                    "-c",
                    "user.name=Fixture",
                    "-c",
                    "user.email=fixture@example.invalid",
                ])
                .args(args)
                .output()
                .unwrap();
            assert!(
                output.status.success(),
                "{}",
                String::from_utf8_lossy(&output.stderr)
            );
        };
        git(&source, &["init", "--initial-branch=main"]);
        git(
            &source,
            &["remote", "add", "origin", "https://example.invalid/orders"],
        );
        fs::write(
            source.join("src/Worker.java"),
            "class Worker { int value() { return 1; } }",
        )
        .unwrap();
        git(&source, &["add", "."]);
        git(&source, &["commit", "-m", "Fixture"]);
        Repository::init(&original, "Architecture").unwrap();
        let repo = Repository::open(&original).unwrap();
        let mut selected = service("orders");
        selected.profile = "source-syntax".into();
        selected.compilations.clear();
        selected.source = Some(SourceConfig {
            roots: vec!["src".into()],
            dialect: "17".into(),
            generated_inputs: vec![],
        });
        selected.target_ref = "main".into();
        repo.service_add(selected, Some(&repo.input_digest().unwrap()))
            .unwrap();
        fs::write(original.join("manual.md"), "Preserve authored guidance.\n").unwrap();
        let original_digest = repo.input_digest().unwrap();
        git(&original, &["init", "--initial-branch=main"]);
        git(&original, &["add", "."]);
        git(&original, &["commit", "-m", "Current documentation"]);
        git(
            temporary.path(),
            &[
                "clone",
                original.to_str().unwrap(),
                cloned.to_str().unwrap(),
            ],
        );
        assert!(!cloned.join(".codeclew").exists());
        assert!(
            Repository::open(&cloned)
                .unwrap_err()
                .message
                .contains("docs init")
        );
        let declaration_bytes = fs::read(cloned.join("catalog/services/orders.json")).unwrap();
        Repository::init(&cloned, "Architecture").unwrap();
        let clone = Repository::open(&cloned).unwrap();
        assert_eq!(clone.input_digest().unwrap(), original_digest);
        assert_eq!(
            fs::read(cloned.join("catalog/services/orders.json")).unwrap(),
            declaration_bytes
        );
        assert_eq!(
            fs::read_to_string(cloned.join("manual.md")).unwrap(),
            "Preserve authored guidance.\n"
        );
        super::super::analysis::bind(&clone, "orders", &source).unwrap();
    }

    #[test]
    fn initialization_rejects_obsolete_and_partial_roots_without_resetting_them() {
        let old = tempfile::tempdir().unwrap();
        let bytes = b"schema: codeclew-documentation/1.0\ntitle: Architecture\n";
        fs::write(old.path().join("codeclew-docs.yaml"), bytes).unwrap();
        for result in [
            Repository::init(old.path(), "Architecture").map(|_| ()),
            Repository::open(old.path()).map(|_| ()),
        ] {
            let error = result.unwrap_err();
            assert!(error.message.contains("DOCS_REINDEX_REQUIRED"));
            assert_eq!(error.details.unwrap()["reason"], "LEGACY_ROOT_SCHEMA");
        }
        assert_eq!(
            fs::read(old.path().join("codeclew-docs.yaml")).unwrap(),
            bytes
        );
        assert!(!old.path().join(".codeclew").exists());
        let (root, repo) = setup();
        let marker = repo.path(".codeclew/cache/object-layout.json").unwrap();
        let layout: Value = serde_json::from_slice(&fs::read(&marker).unwrap()).unwrap();
        let database = repo.path(layout["database"].as_str().unwrap()).unwrap();
        drop(repo);
        fs::remove_file(&database).unwrap();
        assert_eq!(
            Repository::init(root.path(), "Architecture")
                .unwrap_err()
                .code,
            ErrorCode::StateCorrupt
        );
        assert!(!database.exists());
        fs::remove_file(&marker).unwrap();
        let retained = root.path().join(".codeclew/cache/retained-data");
        fs::write(&retained, b"keep").unwrap();
        assert!(
            Repository::init(root.path(), "Architecture")
                .unwrap_err()
                .message
                .contains("OBJECT_LAYOUT_UNDETERMINED")
        );
        assert_eq!(fs::read(retained).unwrap(), b"keep");
        assert!(!marker.exists());
    }

    #[test]
    fn records_survive_reopen_and_detect_concurrent_writes() {
        let (t, r) = setup();
        let first = r.input_digest().unwrap();
        let s = service("orders");
        r.service_add(s.clone(), Some(&first)).unwrap();
        assert!(r.service_add(service("inventory"), Some(&first)).is_err());
        assert_eq!(r.service_add(s, Some(&first)).unwrap()["status"], "CURRENT");
        let reopened = Repository::open(t.path()).unwrap();
        assert_eq!(reopened.services().unwrap().len(), 1);
    }
    #[test]
    fn detects_concurrent_manifest_edit_but_accepts_semantically_equal_yaml() {
        let (t, r) = setup();
        let before = r.input_digest().unwrap();
        let manifest_path = r.root.join("codeclew-docs.yaml");

        fs::write(
            &manifest_path,
            "# Formatting and comments are not part of manifest identity.\n\ntitle: Architecture\nschema: codeclew-documentation/2.0\n",
        )
        .unwrap();
        assert_eq!(r.input_digest().unwrap(), before);

        fs::write(
            &manifest_path,
            "schema: codeclew-documentation/2.0\ntitle: Changed title\n",
        )
        .unwrap();
        let error = r.input_digest().unwrap_err();
        assert_eq!(error.code, ErrorCode::WwConflict);
        assert!(error.message.contains("reopen the repository"));
        let write_error = r.service_add(service("orders"), Some(&before)).unwrap_err();
        assert_eq!(write_error.code, ErrorCode::WwConflict);
        assert!(!r.root.join("catalog/services/orders.json").exists());

        let reopened = Repository::open(t.path()).unwrap();
        let after = reopened.input_digest().unwrap();
        assert_ne!(after, before);
        reopened
            .service_add(service("orders"), Some(&after))
            .unwrap();
        assert!(reopened.root.join("catalog/services/orders.json").exists());
    }
    #[test]
    fn compilation_limit_service_accepts_128_and_rejects_129_selectors() {
        let (t, r) = setup();
        let mut s = service("sales");
        let selectors = (0..128)
            .map(|index| format!(":m{index}/main"))
            .collect::<Vec<_>>();
        s.compilations = selectors.clone();
        assert_eq!(s.compilations.len(), 128);
        r.service_add(s.clone(), Some(&r.input_digest().unwrap()))
            .unwrap();

        let mut over = s;
        over.compilations = (0..129)
            .map(|index| format!(":m{index}/main"))
            .collect::<Vec<_>>();
        assert!(super::validate_service(&over).is_err());
        assert!(
            Repository::open(t.path())
                .unwrap()
                .services()
                .unwrap()
                .iter()
                .all(|x| x.1.id != "over")
        );
    }
    #[test]
    fn logical_interactions_cannot_invent_wire_details_or_captured_receivers() {
        let services = BTreeMap::from([("orders".into(), service("orders"))]);
        let base = json!({"schema":"codeclew-documentation-interaction/1.0","id":"save","title":"Attempt save","from":{"service":"orders"},"to":{"service":"logical-store"},"external":true,"externalService":"logical-store","transport":{"kind":"logical"},"declaration":{"origin":"agent-proposal","rationale":"Source call only; storage identity and durability unknown"}});
        let interaction: Interaction = serde_json::from_value(base.clone()).unwrap();
        validate_interaction(&interaction, &services).unwrap();
        for (field, value) in [
            ("method", json!("POST")),
            ("path", json!("/save")),
            ("topic", json!("saved")),
        ] {
            let mut bad = base.clone();
            bad["transport"][field] = value;
            assert!(
                validate_interaction(&serde_json::from_value(bad).unwrap(), &services).is_err()
            );
        }
        for (field, value) in [
            ("external", json!(false)),
            ("externalService", Value::Null),
            ("contractReference", json!("http-operation")),
            (
                "addresses",
                json!([{"url":"https://example.invalid/","source":"configuration"}]),
            ),
        ] {
            let mut bad = base.clone();
            bad[field] = value;
            assert!(
                validate_interaction(&serde_json::from_value(bad).unwrap(), &services).is_err()
            );
        }
    }

    #[test]
    fn rejects_unknown_fields_and_dangling_references() {
        let (_t, r) = setup();
        let input = r.input_digest().unwrap();
        r.service_add(service("orders"), Some(&input)).unwrap();
        let i = json!({"schema":"codeclew-documentation-interaction/1.0","id":"reserve","title":"Reserve","from":{"service":"orders"},"to":{"service":"missing"},"transport":{"kind":"http"},"declaration":{"origin":"human","rationale":"Engineer declaration"}});
        assert!(
            r.interaction_put(
                serde_json::from_value(i.clone()).unwrap(),
                Some(&r.input_digest().unwrap())
            )
            .is_err()
        );
        let mut bad = i;
        bad["unexpected"] = json!(true);
        assert!(serde_json::from_value::<Interaction>(bad).is_err());
    }
    #[test]
    fn preserves_manual_prose_and_refuses_escaping_paths() {
        let (_t, r) = setup();
        fs::write(r.root.join("AGENTS.md"), "Existing instructions\n").unwrap();
        fs::write(r.root.join("docs/manual.md"), "Human prose\n").unwrap();
        Repository::init(&r.root, "Architecture").unwrap();
        assert_eq!(
            fs::read_to_string(r.root.join("AGENTS.md")).unwrap(),
            "Existing instructions\n"
        );
        assert_eq!(
            fs::read_to_string(r.root.join("docs/manual.md")).unwrap(),
            "Human prose\n"
        );
        for path in [
            "../outside",
            "/tmp/outside",
            "docs/../../outside",
            "docs/link:evil",
        ] {
            assert!(r.path(path).is_err());
        }
    }
    #[cfg(unix)]
    #[test]
    fn receipt_waiting_process_is_cancellable() {
        use std::process::{Command, Stdio};
        use std::time::{Duration, Instant};

        const ROOT: &str = "CODECLEW_RECEIPT_WAIT_TEST_ROOT";
        if let Some(root) = std::env::var_os(ROOT) {
            let repo = Repository::open(Path::new(&root)).unwrap();
            fs::write(repo.root.join("wait-ready"), b"ready").unwrap();
            let _lock = repo.read_receipt_lock().unwrap();
            return;
        }
        let (_temporary, repo) = setup();
        let held = repo.lock().unwrap();
        let mut child = Command::new(std::env::current_exe().unwrap())
            .args([
                "--exact",
                "documentation::store::tests::receipt_waiting_process_is_cancellable",
            ])
            .env(ROOT, &repo.root)
            .stdout(Stdio::null())
            .stderr(Stdio::null())
            .spawn()
            .unwrap();
        let deadline = Instant::now() + Duration::from_secs(5);
        while !repo.root.join("wait-ready").exists() && Instant::now() < deadline {
            std::thread::sleep(Duration::from_millis(5));
        }
        let ready = repo.root.join("wait-ready").exists();
        let waiting = child.try_wait().unwrap().is_none();
        child.kill().unwrap();
        assert!(!child.wait().unwrap().success());
        drop(held);
        assert!(ready && waiting);
        assert!(repo.read_receipt_lock().is_ok());
    }

    #[cfg(unix)]
    #[test]
    fn rejects_symlinked_output_and_writer_overlap() {
        let (t, r) = setup();
        std::os::unix::fs::symlink(t.path(), r.root.join("docs/link")).unwrap();
        assert!(r.path("docs/link/escape").is_err());
        let _lock = r.lock().unwrap();
        assert!(r.lock().is_err());
    }

    #[test]
    fn per_service_annotation_processor_paths_are_validated() {
        let mut s = service("orders");
        s.annotation_processor_paths = vec!["org.projectlombok:lombok:1.18.22".into()];
        assert!(validate_service(&s).is_ok());

        // Malformed or oversized selections are rejected.
        for bad in [
            "org.projectlombok",
            "org.projectlombok:lombok",
            "org.projectlombok:lombok:",
            "org.projectlombok:lombok:1.18.22:extra",
            "org/projectlombok:lombok:1.18.22",
        ] {
            let mut s = service("orders");
            s.annotation_processor_paths = vec![bad.into()];
            let error = validate_service(&s).unwrap_err();
            assert_eq!(error.code, ErrorCode::InvalidInput, "{bad}: {error}");
        }

        let mut s = service("orders");
        s.annotation_processor_paths = (0..33).map(|i| format!("org.example:p{i}:1.0")).collect();
        let error = validate_service(&s).unwrap_err();
        assert_eq!(error.code, ErrorCode::InvalidInput);
    }
}

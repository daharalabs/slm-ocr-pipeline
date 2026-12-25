//! Starts the job store's server, Valkey, from `compose.yaml`, on a free port
//! and in a Compose project of its own, and removes it afterwards.
//!
//! Without Docker a test returns early, saying why on standard error. With
//! `SLM_OCR_REQUIRE_VALKEY=1`, as in CI, it fails instead.

// Each test binary uses its own part of this module.
#![allow(dead_code)]

pub mod contract;
pub mod documents;
pub mod http;
pub mod scrape;

use std::cell::RefCell;
use std::collections::HashMap;
use std::env::VarError;
use std::io::{BufRead, BufReader, Write};
use std::net::{TcpListener, TcpStream};
use std::path::PathBuf;
use std::process::{Command, Stdio};
use std::sync::{Arc, Mutex, Once};
use std::time::{Duration, Instant};

use redis::aio::MultiplexedConnection;
use slm_ocr_api::config::Config;
use uuid::Uuid;

/// Set to 1, as CI does, to fail rather than skip without Docker.
const REQUIRE_VARIABLE: &str = "SLM_OCR_REQUIRE_VALKEY";

/// A running Valkey.
pub struct Valkey {
    project: String,
    port: u16,
    maxmemory: Option<String>,
}

impl Valkey {
    /// Start the service as `compose.yaml` has it. `None` when Docker is not
    /// there, so the test can return early.
    pub async fn start() -> Option<Self> {
        Self::launch(None).await
    }

    /// Start it with `SLM_OCR_VALKEY_MAXMEMORY` set to `maxmemory`.
    pub async fn start_with_maxmemory(maxmemory: &str) -> Option<Self> {
        Self::launch(Some(maxmemory.to_owned())).await
    }

    async fn launch(maxmemory: Option<String>) -> Option<Self> {
        if let Some(reason) = why_docker_is_unavailable() {
            let required = std::env::var(REQUIRE_VARIABLE).is_ok_and(|value| value == "1");
            assert!(!required, "{reason} ({REQUIRE_VARIABLE}=1)");
            // Written directly, so that the test harness does not capture it.
            let _ = writeln!(std::io::stderr(), "skipped, no Valkey: {reason}");
            return None;
        }
        let id = Uuid::new_v4().simple().to_string();
        let mut valkey = Self {
            project: format!("slm-ocr-valkey-test-{}", &id[..8]),
            port: 0,
            maxmemory,
        };
        // Another process may take the port between choosing and binding it.
        for attempt in 1.. {
            valkey.port = free_port();
            match valkey.compose(&["up", "--detach", "valkey"]) {
                Ok(_) => break,
                Err(error) if attempt == 3 => panic!("{error}"),
                Err(_) => {}
            }
        }
        valkey.wait_until_ready().await;
        Some(valkey)
    }

    /// The URL of the server.
    pub fn url(&self) -> String {
        format!("redis://127.0.0.1:{}", self.port)
    }

    /// A connection of the test's own, beside the API's.
    pub async fn connection(&self) -> MultiplexedConnection {
        connect(&self.url()).await.unwrap()
    }

    /// Stop the server, keeping its container and its port.
    pub fn stop(&self) {
        self.compose(&["stop", "--timeout", "5", "valkey"]).unwrap();
    }

    /// Start the server again after [`Valkey::stop`].
    pub async fn start_again(&self) {
        self.compose(&["start", "valkey"]).unwrap();
        self.wait_until_ready().await;
    }

    /// Freeze the server's process: its connections stay open and nothing is
    /// answered, until the guard is dropped.
    pub fn pause(&self) -> Paused<'_> {
        self.compose(&["pause", "valkey"]).unwrap();
        Paused(self)
    }

    async fn wait_until_ready(&self) {
        let deadline = Instant::now() + Duration::from_secs(60);
        loop {
            if let Ok(mut connection) = connect(&self.url()).await
                && redis::cmd("PING")
                    .query_async::<String>(&mut connection)
                    .await
                    .is_ok()
            {
                return;
            }
            assert!(
                Instant::now() < deadline,
                "Valkey at {} was not ready in 60 s:\n{}",
                self.url(),
                self.compose(&["logs", "--tail", "50", "valkey"])
                    .unwrap_or_else(|error| error)
            );
            tokio::time::sleep(Duration::from_millis(50)).await;
        }
    }

    fn compose(&self, arguments: &[&str]) -> Result<String, String> {
        let file = PathBuf::from(env!("CARGO_MANIFEST_DIR")).join("../../compose.yaml");
        let mut command = Command::new("docker");
        command
            .args(["compose", "--profile", "valkey", "--file"])
            .arg(file)
            .args(["--project-name", &self.project])
            .args(arguments)
            .env("SLM_OCR_VALKEY_PORT", self.port.to_string())
            .env_remove("SLM_OCR_VALKEY_MAXMEMORY")
            .stdin(Stdio::null());
        if let Some(maxmemory) = &self.maxmemory {
            command.env("SLM_OCR_VALKEY_MAXMEMORY", maxmemory);
        }
        let output = command.output().map_err(|error| error.to_string())?;
        if output.status.success() {
            Ok(String::from_utf8_lossy(&output.stdout).into_owned())
        } else {
            Err(format!(
                "`docker compose {}` failed:\n{}",
                arguments.join(" "),
                String::from_utf8_lossy(&output.stderr)
            ))
        }
    }
}

/// A server frozen by [`Valkey::pause`], unfrozen when dropped.
pub struct Paused<'a>(&'a Valkey);

impl Drop for Paused<'_> {
    fn drop(&mut self) {
        if let Err(error) = self.0.compose(&["unpause", "valkey"]) {
            let _ = writeln!(std::io::stderr(), "{error}");
        }
    }
}

impl Drop for Valkey {
    fn drop(&mut self) {
        if let Err(error) =
            self.compose(&["down", "--volumes", "--remove-orphans", "--timeout", "5"])
        {
            let _ = writeln!(std::io::stderr(), "{error}");
        }
    }
}

fn why_docker_is_unavailable() -> Option<String> {
    // `version` asks the daemon; `compose version` asks for the plugin.
    for arguments in [&["version"][..], &["compose", "version"]] {
        let command = format!("`docker {}`", arguments.join(" "));
        match Command::new("docker").args(arguments).output() {
            Err(error) => return Some(format!("{command} could not run: {error}")),
            Ok(output) if !output.status.success() => {
                return Some(format!(
                    "{command} failed: {}",
                    String::from_utf8_lossy(&output.stderr).trim()
                ));
            }
            Ok(_) => {}
        }
    }
    None
}

/// A connection that waits long enough for a busy machine.
async fn connect(url: &str) -> redis::RedisResult<MultiplexedConnection> {
    let patient = redis::AsyncConnectionConfig::new()
        .set_connection_timeout(Some(Duration::from_secs(30)))
        .set_response_timeout(Some(Duration::from_secs(30)));
    redis::Client::open(url)?
        .get_multiplexed_async_connection_with_config(&patient)
        .await
}

/// A port nothing listens on at the moment.
pub fn free_port() -> u16 {
    TcpListener::bind("127.0.0.1:0")
        .unwrap()
        .local_addr()
        .unwrap()
        .port()
}

/// The commands the server runs, as `MONITOR` reports them.
pub struct Monitor(BufReader<TcpStream>);

impl Monitor {
    pub fn start(valkey: &Valkey) -> Self {
        let address = valkey.url().replace("redis://", "");
        let mut stream = TcpStream::connect(address).unwrap();
        stream
            .set_read_timeout(Some(Duration::from_secs(30)))
            .unwrap();
        stream.write_all(b"MONITOR\r\n").unwrap();
        let mut monitor = Self(BufReader::new(stream));
        assert_eq!(monitor.line(), "+OK");
        monitor
    }

    fn line(&mut self) -> String {
        let mut line = String::new();
        self.0.read_line(&mut line).unwrap();
        line.trim_end().to_owned()
    }

    /// Each line before the one that holds `marker`, as in
    /// `+1.5 [0 127.0.0.1:5000] "HSET" "key"`.
    pub fn lines_until(&mut self, marker: &str) -> Vec<String> {
        std::iter::from_fn(|| Some(self.line()))
            .take_while(|line| !line.contains(marker))
            .collect()
    }

    /// Each command seen before the one that holds `marker`, as the client that
    /// sent it and the command's name.
    pub fn commands_until(&mut self, marker: &str) -> Vec<(String, String)> {
        self.lines_until(marker)
            .iter()
            .map(|line| {
                let (before, after) = line.split_once("] \"").unwrap();
                let client = before.rsplit(' ').next().unwrap().to_owned();
                let name = after.split('"').next().unwrap().to_uppercase();
                (client, name)
            })
            .collect()
    }
}

thread_local! {
    /// Where what this thread logs is kept, when it is.
    static SINK: RefCell<Option<Captured>> = const { RefCell::new(None) };
}

/// Ends the capture when dropped.
pub struct Capture;

impl Drop for Capture {
    fn drop(&mut self) {
        SINK.set(None);
    }
}

/// Writes to the sink of the thread that logs, if it has one.
struct ThisThreads;

impl Write for ThisThreads {
    fn write(&mut self, bytes: &[u8]) -> std::io::Result<usize> {
        SINK.with_borrow_mut(|sink| match sink {
            Some(sink) => sink.write(bytes),
            None => Ok(bytes.len()),
        })
    }

    fn flush(&mut self) -> std::io::Result<()> {
        Ok(())
    }
}

/// The log, as the API's subscriber writes it.
#[derive(Clone, Default)]
pub struct Captured(Arc<Mutex<Vec<u8>>>);

impl Captured {
    /// Write here what this thread logs, until the guard is dropped.
    pub fn capture(&self) -> Capture {
        // One subscriber for the process, set once. A subscriber of a thread's
        // own would miss a line whose place in the code another test's thread,
        // which has none, reached first.
        static SUBSCRIBER: Once = Once::new();
        SUBSCRIBER.call_once(|| {
            let subscriber = slm_ocr_api::logging::subscriber(|| ThisThreads);
            tracing::subscriber::set_global_default(subscriber).unwrap();
        });
        SINK.set(Some(self.clone()));
        Capture
    }

    /// Everything written.
    pub fn text(&self) -> String {
        String::from_utf8(self.0.lock().unwrap().clone()).unwrap()
    }

    /// Each line, which is one JSON object.
    pub fn lines(&self) -> Vec<serde_json::Value> {
        self.text()
            .lines()
            .map(|line| serde_json::from_str(line).unwrap())
            .collect()
    }
}

impl Write for Captured {
    fn write(&mut self, bytes: &[u8]) -> std::io::Result<usize> {
        self.0.lock().unwrap().extend_from_slice(bytes);
        Ok(bytes.len())
    }

    fn flush(&mut self) -> std::io::Result<()> {
        Ok(())
    }
}

/// The API's configuration for a server at `url`, with `overrides`.
pub fn config(url: &str, overrides: &[(&str, &str)]) -> Config {
    let mut vars = HashMap::from([("API_REDIS_URL", url)]);
    vars.extend(overrides.iter().copied());
    Config::from_vars(|name| {
        vars.get(name)
            .map(|value| (*value).to_owned())
            .ok_or(VarError::NotPresent)
    })
    .unwrap()
}

/// Set to 1, as CI does, to fail rather than skip without the checker.
const REQUIRE_CHECKER_VARIABLE: &str = "SLM_OCR_REQUIRE_CHECKER";

/// The real checker, `slm-ocr-check-document`, where `just` puts it: on `PATH`,
/// from the project's Python environment. `None` when it is not there, so the
/// test can return early.
pub fn real_checker() -> Option<PathBuf> {
    let name = format!("slm-ocr-check-document{}", std::env::consts::EXE_SUFFIX);
    let found = std::env::var_os("PATH").and_then(|path| {
        std::env::split_paths(&path)
            .map(|directory| directory.join(&name))
            .find(|program| program.is_file())
    });
    if found.is_none() {
        let reason = format!("{name} is not on PATH; run the tests through `just test-rust`");
        let required = std::env::var(REQUIRE_CHECKER_VARIABLE).is_ok_and(|value| value == "1");
        assert!(!required, "{reason} ({REQUIRE_CHECKER_VARIABLE}=1)");
        // Written directly, so that the test harness does not capture it.
        let _ = writeln!(std::io::stderr(), "skipped, no checker: {reason}");
    }
    found
}

/// Whether there is a process with this ID.
#[cfg(unix)]
pub fn exists(process: &str) -> bool {
    Command::new("kill")
        .args(["-0", process])
        .stderr(Stdio::null())
        .status()
        .unwrap()
        .success()
}

/// The root of the repository.
pub fn root() -> PathBuf {
    PathBuf::from(env!("CARGO_MANIFEST_DIR")).join("../..")
}

/// A new, empty directory of this test's own.
pub fn scratch() -> PathBuf {
    let directory = PathBuf::from(env!("CARGO_TARGET_TMPDIR")).join(Uuid::new_v4().to_string());
    std::fs::create_dir_all(&directory).unwrap();
    directory
}

/// Write the large images `names` of `core/tests/large_documents.py`, or every
/// one when none is named, into `directory`, with the Python that `checker` runs
/// on.
pub fn make_large_documents(
    checker: &std::path::Path,
    directory: &std::path::Path,
    names: &[&str],
) {
    let python = checker.with_file_name(format!("python{}", std::env::consts::EXE_SUFFIX));
    let made = Command::new(&python)
        .arg(root().join("core/tests/large_documents.py"))
        .arg(directory)
        .args(names)
        .status()
        .unwrap();
    assert!(
        made.success(),
        "{} did not make the large documents",
        python.display()
    );
}

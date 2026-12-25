//! The API as a process: what it does at startup, as the job store comes and
//! goes, and when it is told to stop.

mod support;

use std::io::{BufRead, BufReader, Read, Write};
use std::net::{SocketAddr, TcpStream};
use std::process::{Child, Command, ExitStatus, Stdio};
use std::sync::mpsc;
use std::time::{Duration, Instant};

use redis::AsyncCommands;
use redis::streams::{StreamInfoGroupsReply, StreamReadOptions, StreamReadReply};
use serde_json::Value;
use support::Valkey;
#[cfg(unix)]
use support::documents::{MULTIPART, document, fixture, multipart};
#[cfg(unix)]
use support::http::post_head;

/// The stand-in checker `name` of `tests/checkers`.
#[cfg(unix)]
fn stand_in(name: &str) -> String {
    format!("{}/tests/checkers/{name}", env!("CARGO_MANIFEST_DIR"))
}

/// The API's command, with no `API_*` variable but those of `vars`, its metrics
/// on a free port, so that two of them never ask for one, and on Unix a checker
/// that accepts anything, so that the tests of the process do not need
/// the Python one. Elsewhere it is the one on `PATH`.
fn command(vars: &[(&str, &str)]) -> Command {
    let mut command = Command::new(env!("CARGO_BIN_EXE_slm-ocr-api"));
    for (name, _) in std::env::vars_os() {
        if name.to_string_lossy().starts_with("API_") {
            command.env_remove(name);
        }
    }
    #[cfg(unix)]
    command.env("API_CHECKER", stand_in("accepts"));
    command.env("API_METRICS_ADDR", "127.0.0.1:0");
    command.envs(vars.iter().copied());
    command.stdin(Stdio::null()).stdout(Stdio::piped());
    command
}

/// A running API, stopped when dropped.
struct Api {
    process: Child,
    address: SocketAddr,
    /// The metrics listener's.
    metrics: SocketAddr,
}

impl Api {
    /// Start the API on a free port against the server at `url`, and wait until
    /// it listens.
    fn start(url: &str) -> Self {
        Self::start_with(url, &[])
    }

    /// [`Api::start`] with the variables of `vars` too.
    fn start_with(url: &str, vars: &[(&str, &str)]) -> Self {
        let mut all = vec![("API_LISTEN_ADDR", "127.0.0.1:0"), ("API_REDIS_URL", url)];
        all.extend_from_slice(vars);
        let mut process = command(&all).spawn().unwrap();
        let output = BufReader::new(process.stdout.take().unwrap());
        let (sender, addresses) = mpsc::channel();
        // Keeps reading, so that the process is never held up by a full pipe.
        std::thread::spawn(move || {
            let mut metrics = None;
            for line in output.lines().map_while(Result::ok) {
                let entry: Value = serde_json::from_str(&line)
                    .unwrap_or_else(|error| panic!("a log line is not JSON ({error}): {line}"));
                println!("api: {line}");
                let address = || entry["address"].as_str().unwrap().parse().unwrap();
                if entry["message"] == "serving metrics" {
                    metrics = Some(address());
                } else if entry["message"] == "listening" {
                    // The metrics are there before the API takes a request.
                    let _ = sender.send(metrics.map(|metrics| (address(), metrics)));
                }
            }
        });
        let (address, metrics) = addresses
            .recv_timeout(Duration::from_secs(30))
            .expect("the API did not start to listen")
            .expect("the API listened before it served its metrics");
        Self {
            process,
            address,
            metrics,
        }
    }

    /// The status and body of `GET path`.
    fn get(&self, path: &str) -> (u16, String) {
        get(self.address, path)
    }

    /// Send the signal `name`: SIGTERM as a cluster does to stop a container,
    /// SIGINT as Ctrl-C does.
    #[cfg(unix)]
    fn signal(&self, name: &str) {
        send_signal(name, &self.process.id().to_string());
    }

    fn exit_status(&mut self, within: Duration) -> ExitStatus {
        exit_status(&mut self.process, within)
    }
}

/// Send the signal `name` to `to`: a process, or with a `-` before it a group.
#[cfg(unix)]
fn send_signal(name: &str, to: &str) {
    let sent = Command::new("kill")
        .args(["-s", name, "--", to])
        .status()
        .unwrap();
    assert!(sent.success());
}

/// How `process` ends. One still running after `within` is killed, and the test
/// fails.
fn exit_status(process: &mut Child, within: Duration) -> ExitStatus {
    let deadline = Instant::now() + within;
    loop {
        if let Some(status) = process.try_wait().unwrap() {
            return status;
        }
        if Instant::now() >= deadline {
            let _ = process.kill();
            let _ = process.wait();
            panic!("the API did not exit within {within:?}");
        }
        std::thread::sleep(Duration::from_millis(10));
    }
}

/// A stand-in's process, killed when dropped if it is still there, so that a
/// failed test leaves none.
#[cfg(unix)]
struct Stray(String);

#[cfg(unix)]
impl Drop for Stray {
    fn drop(&mut self) {
        if support::exists(&self.0) {
            send_signal("KILL", &self.0);
        }
    }
}

/// The process of the stand-in at `program`, once it has written the whole of
/// its ID.
#[cfg(unix)]
fn running_checker(program: &std::path::Path) -> Stray {
    let deadline = Instant::now() + Duration::from_secs(10);
    loop {
        match std::fs::read_to_string(program.with_file_name("pid")) {
            Ok(checker) if checker.ends_with('\n') => return Stray(checker.trim().to_owned()),
            _ => std::thread::sleep(Duration::from_millis(10)),
        }
        assert!(Instant::now() < deadline, "the checker did not start");
    }
}

/// Wait 5 s at most for `checker` to be gone: the runtime reaps a killed child
/// in its own time.
#[cfg(unix)]
#[track_caller]
fn assert_gone(checker: &Stray, otherwise: &str) {
    let deadline = Instant::now() + Duration::from_secs(5);
    while support::exists(&checker.0) {
        assert!(Instant::now() < deadline, "{otherwise}");
        std::thread::sleep(Duration::from_millis(10));
    }
}

/// Send a submission of a document, and give the connection its answer comes on.
#[cfg(unix)]
fn submit(address: SocketAddr) -> TcpStream {
    let body = multipart(&[document(fixture("one-page.pdf"))]);
    let mut stream = TcpStream::connect(address).unwrap();
    stream
        .set_read_timeout(Some(Duration::from_secs(30)))
        .unwrap();
    let head = post_head("/v1/jobs", MULTIPART, body.len());
    stream.write_all(head.as_bytes()).unwrap();
    stream.write_all(&body).unwrap();
    stream
}

/// An API whose checker hangs on the first document submitted to it, and the
/// checker's path.
#[cfg(unix)]
fn api_with_a_checker_that_hangs(url: &str, vars: &[(&str, &str)]) -> (Api, std::path::PathBuf) {
    let program = support::scratch().join("hangs-on-its-second-document");
    std::os::unix::fs::symlink(stand_in("hangs-on-its-second-document"), &program).unwrap();
    let mut all = vec![
        ("API_CHECKER", program.to_str().unwrap()),
        // So that it is not the time limit that ends the checker.
        ("API_CHECK_TIMEOUT", "60"),
    ];
    all.extend_from_slice(vars);
    (Api::start_with(url, &all), program)
}

/// Whether there is a checker for an API under test to start with: on Unix the
/// stand-in, elsewhere the one on `PATH`, without which a test returns early.
fn has_checker() -> bool {
    cfg!(unix) || support::real_checker().is_some()
}

impl Drop for Api {
    fn drop(&mut self) {
        let _ = self.process.kill();
        let _ = self.process.wait();
    }
}

fn get(address: SocketAddr, path: &str) -> (u16, String) {
    let mut stream = TcpStream::connect(address).unwrap();
    stream
        .set_read_timeout(Some(Duration::from_secs(30)))
        .unwrap();
    write!(
        stream,
        "GET {path} HTTP/1.1\r\nHost: api\r\nConnection: close\r\n\r\n"
    )
    .unwrap();
    let mut answer = String::new();
    stream.read_to_string(&mut answer).unwrap();
    let (head, body) = answer.split_once("\r\n\r\n").unwrap();
    let status = head.split_whitespace().nth(1).unwrap().parse().unwrap();
    (status, body.to_owned())
}

/// The names of the groups of the job stream.
async fn groups(valkey: &Valkey) -> Vec<String> {
    let reply: StreamInfoGroupsReply = valkey
        .connection()
        .await
        .xinfo_groups("slm-ocr:jobs")
        .await
        .unwrap();
    reply.groups.into_iter().map(|group| group.name).collect()
}

/// The `job_id` of each entry the group `workers` still has to deliver.
async fn delivered(valkey: &Valkey) -> Vec<String> {
    let reply: StreamReadReply = valkey
        .connection()
        .await
        .xread_options(
            &["slm-ocr:jobs"],
            &[">"],
            &StreamReadOptions::default().group("workers", "test"),
        )
        .await
        .unwrap();
    reply
        .keys
        .iter()
        .flat_map(|stream| &stream.ids)
        .map(|entry| entry.get("job_id").unwrap())
        .collect()
}

async fn add_entry(valkey: &Valkey, job_id: &str) {
    let _: String = valkey
        .connection()
        .await
        .xadd("slm-ocr:jobs", "*", &[("job_id", job_id)])
        .await
        .unwrap();
}

#[tokio::test]
async fn starting_twice_against_one_server_leaves_one_group() {
    if !has_checker() {
        return;
    }
    let Some(valkey) = Valkey::start().await else {
        return;
    };

    let first = Api::start(&valkey.url());
    assert_eq!(groups(&valkey).await, ["workers"]);
    let second = Api::start(&valkey.url());

    assert_eq!(groups(&valkey).await, ["workers"]);
    assert_eq!(first.get("/readyz").0, 200);
    assert_eq!(second.get("/readyz").0, 200);
}

#[tokio::test]
async fn entries_added_before_the_api_starts_are_delivered() {
    if !has_checker() {
        return;
    }
    let Some(valkey) = Valkey::start().await else {
        return;
    };
    add_entry(&valkey, "early-1").await;
    add_entry(&valkey, "early-2").await;

    let _api = Api::start(&valkey.url());

    assert_eq!(delivered(&valkey).await, ["early-1", "early-2"]);
}

#[tokio::test]
async fn readiness_follows_the_server_and_liveness_does_not() {
    if !has_checker() {
        return;
    }
    let Some(valkey) = Valkey::start().await else {
        return;
    };
    let mut api = Api::start(&valkey.url());
    assert_eq!(api.get("/readyz").0, 200);

    valkey.stop();
    let asked = Instant::now();
    let (status, body) = api.get("/readyz");
    let took = asked.elapsed();

    assert_eq!(status, 503, "{body}");
    assert!(took < Duration::from_secs(2), "{took:?}");
    assert_eq!(api.get("/healthz").0, 200);

    valkey.start_again().await;
    let deadline = Instant::now() + Duration::from_secs(10);
    while api.get("/readyz").0 != 200 {
        assert!(Instant::now() < deadline, "not ready again in 10 s");
        tokio::time::sleep(Duration::from_millis(100)).await;
    }
    assert!(
        api.process.try_wait().unwrap().is_none(),
        "the API restarted"
    );
}

#[tokio::test]
async fn an_api_started_without_a_server_creates_the_group_once_it_is_there() {
    if !has_checker() {
        return;
    }
    let Some(valkey) = Valkey::start().await else {
        return;
    };
    valkey.stop();

    let api = Api::start(&valkey.url());
    assert_eq!(api.get("/healthz").0, 200);
    assert_eq!(api.get("/readyz").0, 503);

    valkey.start_again().await;
    assert_eq!(api.get("/readyz").0, 200);
    assert_eq!(groups(&valkey).await, ["workers"]);
}

#[tokio::test]
async fn readyz_creates_the_group_again_after_the_server_lost_its_data() {
    if !has_checker() {
        return;
    }
    let Some(valkey) = Valkey::start().await else {
        return;
    };
    let api = Api::start(&valkey.url());
    let () = redis::cmd("FLUSHALL")
        .query_async(&mut valkey.connection().await)
        .await
        .unwrap();
    add_entry(&valkey, "after-the-loss").await;

    assert_eq!(api.get("/readyz").0, 200);

    assert_eq!(groups(&valkey).await, ["workers"]);
    assert_eq!(delivered(&valkey).await, ["after-the-loss"]);
}

#[tokio::test]
async fn a_full_server_that_has_the_group_is_still_ready() {
    if !has_checker() {
        return;
    }
    let Some(valkey) = Valkey::start().await else {
        return;
    };
    let api = Api::start(&valkey.url());
    let mut server = valkey.connection().await;
    let () = redis::cmd("CONFIG")
        .arg("SET")
        .arg("maxmemory")
        .arg("1mb")
        .query_async(&mut server)
        .await
        .unwrap();
    // It now refuses writes, XGROUP CREATE among them.
    let refused: redis::RedisResult<()> = server.set("probe", "x").await;
    assert_eq!(refused.unwrap_err().code(), Some("OOM"));

    assert_eq!(api.get("/readyz").0, 200);
}

/// A server that takes connections and never answers, and says when something
/// was sent to it.
#[cfg(unix)]
fn silent_server() -> (String, mpsc::Receiver<()>) {
    let listener = std::net::TcpListener::bind("127.0.0.1:0").unwrap();
    let url = format!("redis://{}", listener.local_addr().unwrap());
    let (sender, sent) = mpsc::channel();
    std::thread::spawn(move || {
        for connection in listener.incoming() {
            let mut connection = connection.unwrap();
            let sender = sender.clone();
            std::thread::spawn(move || {
                let mut bytes = [0; 4096];
                while connection.read(&mut bytes).is_ok_and(|read| read > 0) {
                    let _ = sender.send(());
                }
            });
        }
    });
    (url, sent)
}

#[cfg(unix)]
#[test]
fn sigterm_lets_the_request_in_flight_finish_and_exits_0() {
    lets_the_request_in_flight_finish_and_exits_0("TERM");
}

#[cfg(unix)]
#[test]
fn sigint_lets_the_request_in_flight_finish_and_exits_0() {
    lets_the_request_in_flight_finish_and_exits_0("INT");
}

#[cfg(unix)]
fn lets_the_request_in_flight_finish_and_exits_0(signal: &str) {
    let (url, sent) = silent_server();
    let mut api = Api::start(&url);
    // Forget what the check at startup sent.
    while sent.recv_timeout(Duration::from_millis(100)).is_ok() {}
    let address = api.address;
    // Takes the whole of readiness's 1 s, because the server says nothing.
    let request = std::thread::spawn(move || get(address, "/readyz"));
    sent.recv_timeout(Duration::from_secs(10))
        .expect("the request did not reach the job store");

    let asked = Instant::now();
    api.signal(signal);

    let (status, body) = request.join().unwrap();
    assert_eq!(status, 503, "{body}");
    assert!(body.contains("service_unavailable"), "{body}");
    assert!(
        asked.elapsed() > Duration::from_millis(300),
        "the request was not in flight"
    );
    assert_eq!(api.exit_status(Duration::from_secs(10)).code(), Some(0));
}

#[cfg(unix)]
#[test]
fn sigterm_does_not_wait_for_a_request_that_stalls_past_the_drain_deadline() {
    let url = format!("redis://127.0.0.1:{}", support::free_port());
    let mut api = Api::start_with(&url, &[("API_SHUTDOWN_TIMEOUT", "1")]);
    // A request whose head never ends.
    let mut stalled = TcpStream::connect(api.address).unwrap();
    write!(stalled, "GET /healthz HTTP/1.1\r\nHost: api\r\n").unwrap();
    // Connections are accepted in turn, so the stalled one is being read once
    // a later one has been answered.
    assert_eq!(api.get("/healthz").0, 200);

    let asked = Instant::now();
    api.signal("TERM");

    assert_eq!(api.exit_status(Duration::from_secs(10)).code(), Some(0));
    let took = asked.elapsed();
    assert!(took >= Duration::from_secs(1), "{took:?}");
}

// Ctrl-C reaches the API's process group, which the checker is not in, so the
// API has to end a check in progress itself.
#[cfg(unix)]
#[test]
fn a_signal_during_the_check_at_startup_stops_the_api_and_its_checker() {
    use std::os::unix::process::CommandExt;

    for signal in ["INT", "TERM"] {
        let program = support::scratch().join("never-ends");
        std::os::unix::fs::symlink(stand_in("never-ends"), &program).unwrap();
        let url = format!("redis://127.0.0.1:{}", support::free_port());
        let mut api = command(&[
            ("API_LISTEN_ADDR", "127.0.0.1:0"),
            ("API_REDIS_URL", &url),
            ("API_CHECKER", program.to_str().unwrap()),
            // So that it is not the time limit that ends the checker.
            ("API_CHECK_TIMEOUT", "60"),
        ])
        // A group of its own, as a shell gives each command it runs.
        .process_group(0)
        .spawn()
        .unwrap();
        let checker = running_checker(&program);

        send_signal(signal, &format!("-{}", api.id()));
        let status = exit_status(&mut api, Duration::from_secs(10));

        assert_gone(&checker, &format!("SIG{signal} left the checker running"));
        assert_eq!(status.code(), Some(0), "SIG{signal}: {status}");
    }
}

/// The log of an API that is expected to stop by itself.
fn stopped_by(vars: &[(&str, &str)]) -> Value {
    let mut api = command(vars).spawn().unwrap();
    // One that does not stop would serve for ever.
    let status = exit_status(&mut api, Duration::from_secs(60));
    assert!(!status.success(), "{vars:?} did not stop the API");
    let mut log = String::new();
    api.stdout.take().unwrap().read_to_string(&mut log).unwrap();
    let last = log.lines().last().expect("nothing was logged");
    serde_json::from_str(last).unwrap_or_else(|error| panic!("not JSON ({error}): {last}"))
}

#[test]
fn an_invalid_value_of_any_variable_stops_the_api_naming_it() {
    for (variable, value) in [
        ("API_LISTEN_ADDR", "localhost"),
        ("API_METRICS_ADDR", "localhost"),
        ("API_METRICS_ADDR", ""),
        ("API_SHUTDOWN_TIMEOUT", "0"),
        ("API_REDIS_URL", "http://localhost"),
        ("API_REDIS_POOL_SIZE", "0"),
        ("API_REDIS_POOL_TIMEOUT", "soon"),
        ("API_REDIS_HIGH_WATER", "1.5"),
        ("API_MAX_UNFINISHED", "0"),
        ("API_MAX_UNFINISHED", ""),
        ("API_MAX_SUBMISSIONS", "0"),
        ("API_BODY_TIMEOUT", "0"),
        ("API_BODY_IDLE_TIMEOUT", "0"),
        ("API_SUBMISSION_WAIT", "0"),
        ("API_KEY_PREFIX", "a b"),
        ("API_JOB_TTL", "1d"),
        ("API_PAGE_LIMIT", "0"),
        ("API_CHECK_TIMEOUT", "-1"),
        ("API_MAX_CHECKS", "0"),
        ("API_CHECKER", ""),
    ] {
        let entry = stopped_by(&[("API_LISTEN_ADDR", "127.0.0.1:0"), (variable, value)]);

        assert_eq!(entry["level"], "ERROR", "{entry}");
        assert!(entry.to_string().contains(variable), "{entry}");
    }
}

#[test]
fn an_address_that_cannot_be_bound_stops_the_api_naming_the_variable() {
    if !has_checker() {
        return;
    }
    let taken = std::net::TcpListener::bind("127.0.0.1:0").unwrap();
    let address = taken.local_addr().unwrap().to_string();
    let url = format!("redis://127.0.0.1:{}", support::free_port());

    let entry = stopped_by(&[("API_LISTEN_ADDR", &address), ("API_REDIS_URL", &url)]);

    assert!(entry.to_string().contains("API_LISTEN_ADDR"), "{entry}");
}

#[test]
fn a_metrics_address_that_cannot_be_bound_stops_the_api_before_it_listens() {
    if !has_checker() {
        return;
    }
    let taken = std::net::TcpListener::bind("127.0.0.1:0").unwrap();
    let address = taken.local_addr().unwrap().to_string();
    let url = format!("redis://127.0.0.1:{}", support::free_port());
    let mut api = command(&[
        ("API_LISTEN_ADDR", "127.0.0.1:0"),
        ("API_REDIS_URL", &url),
        ("API_METRICS_ADDR", &address),
    ])
    .spawn()
    .unwrap();

    let status = exit_status(&mut api, Duration::from_secs(60));

    let mut log = String::new();
    api.stdout.take().unwrap().read_to_string(&mut log).unwrap();
    assert!(!status.success(), "{log}");
    assert!(log.contains("API_METRICS_ADDR: cannot listen on"), "{log}");
    assert!(!log.contains(r#""message":"listening""#), "{log}");
}

#[test]
fn the_api_s_port_does_not_serve_the_metrics() {
    if !has_checker() {
        return;
    }
    let url = format!("redis://127.0.0.1:{}", support::free_port());

    let api = Api::start(&url);

    assert_eq!(api.get("/metrics").0, 404);
    let (status, metrics) = get(api.metrics, "/metrics");
    assert_eq!(status, 200);
    assert!(metrics.contains("slm_ocr_api_job_store_up 0"), "{metrics}");
}

/// The status and body of the answer to a submission.
#[cfg(unix)]
fn answer_on(mut stream: TcpStream) -> String {
    let mut answer = String::new();
    stream.read_to_string(&mut answer).unwrap();
    answer
}

#[cfg(unix)]
#[test]
fn the_metrics_are_served_until_the_api_has_drained() {
    let url = format!("redis://127.0.0.1:{}", support::free_port());
    let (mut api, program) = api_with_a_checker_that_hangs(&url, &[("API_SHUTDOWN_TIMEOUT", "3")]);
    let client = submit(api.address);
    let checker = running_checker(&program);
    api.signal("TERM");
    // The API takes no more connections, and drains.
    let deadline = Instant::now() + Duration::from_secs(2);
    while TcpStream::connect(api.address).is_ok() {
        assert!(Instant::now() < deadline, "the API still takes connections");
        std::thread::sleep(Duration::from_millis(10));
    }

    let (status, metrics) = get(api.metrics, "/metrics");

    assert_eq!(status, 200);
    assert!(
        metrics.contains("slm_ocr_api_submissions_in_progress 1\n"),
        "{metrics}"
    );
    assert_eq!(api.exit_status(Duration::from_secs(10)).code(), Some(0));
    assert_eq!(answer_on(client), "", "the request was answered");
    assert_gone(&checker, "the checker outlived the API");
    assert!(TcpStream::connect(api.metrics).is_err());
}

#[test]
fn an_api_whose_checker_cannot_check_stops_at_startup_naming_the_variable() {
    let url = format!("redis://127.0.0.1:{}", support::free_port());
    let mut programs = vec!["/no/such/checker".to_owned()];
    #[cfg(unix)]
    programs.extend(["exits-without-verdict", "answers-something-else"].map(stand_in));

    for program in &programs {
        let entry = stopped_by(&[
            ("API_LISTEN_ADDR", "127.0.0.1:0"),
            ("API_REDIS_URL", &url),
            ("API_CHECKER", program),
        ]);

        assert_eq!(entry["level"], "ERROR", "{entry}");
        assert!(entry.to_string().contains("API_CHECKER: "), "{entry}");
        assert!(entry.to_string().contains(program.as_str()), "{entry}");
    }
}

#[test]
fn the_api_starts_with_the_project_s_checker() {
    if support::real_checker().is_none() {
        return;
    }
    let url = format!("redis://127.0.0.1:{}", support::free_port());

    // The default, found on `PATH`.
    let api = Api::start_with(&url, &[("API_CHECKER", "slm-ocr-check-document")]);

    assert_eq!(api.get("/healthz").0, 200);
}

// The checker parses untrusted documents, and has no use for the job store's
// password.
#[cfg(unix)]
#[test]
fn the_checker_is_not_given_the_job_store_s_url() {
    let url = format!("redis://:secret@127.0.0.1:{}", support::free_port());
    let program = stand_in("accepts-without-the-store-url");

    let api = Api::start_with(&url, &[("API_CHECKER", &program)]);

    assert_eq!(api.get("/healthz").0, 200);
}

/// The most the process `id` has had resident, in bytes. Linux keeps the figure.
#[cfg(target_os = "linux")]
fn peak_resident(id: u32) -> u64 {
    let status = std::fs::read_to_string(format!("/proc/{id}/status")).unwrap();
    let line = status
        .lines()
        .find_map(|line| line.strip_prefix("VmHWM:"))
        .expect("no VmHWM");
    let kib: u64 = line.trim().trim_end_matches(" kB").parse().unwrap();
    kib * 1024
}

/// The body limit is what bounds the memory a submission takes: of a document
/// far over it, no more than the limit is kept. The answer is the same without
/// the limit, so only memory tells.
#[cfg(target_os = "linux")]
#[test]
fn a_document_far_over_the_limit_is_not_kept_in_memory() {
    const MIB: usize = 1024 * 1024;
    const SENT: usize = 384 * MIB;
    let url = format!("redis://127.0.0.1:{}", support::free_port());
    let api = Api::start(&url);
    // A body with an empty document, to be filled between its head and its end.
    let empty = multipart(&[document("")]);
    let head_ends = empty.windows(4).position(|bytes| bytes == b"\r\n\r\n");
    let (before, after) = empty.split_at(head_ends.unwrap() + 4);
    let mut stream = TcpStream::connect(api.address).unwrap();
    stream
        .set_read_timeout(Some(Duration::from_secs(60)))
        .unwrap();
    let head = post_head("/v1/jobs", MULTIPART, empty.len() + SENT);
    stream.write_all(head.as_bytes()).unwrap();
    stream.write_all(before).unwrap();
    let chunk = vec![0; MIB];
    for _ in 0..SENT / MIB {
        stream.write_all(&chunk).unwrap();
    }
    stream.write_all(after).unwrap();
    let mut answer = String::new();
    stream.read_to_string(&mut answer).unwrap();

    assert!(answer.starts_with("HTTP/1.1 413 "), "{answer}");
    let peak = peak_resident(api.process.id());
    println!("peak resident: {} MiB", peak / MIB as u64);
    // Under 30 MiB as built: the limit, and what the process is without it.
    assert!(peak < 128 * MIB as u64, "{} MiB", peak / MIB as u64);
}

/// The future of the request is dropped with its connection: the checker is
/// killed, and the check's slot and the submission's turn are free again.
#[cfg(unix)]
#[tokio::test]
async fn a_client_that_disconnects_during_a_check_ends_the_checker() {
    let Some(valkey) = Valkey::start().await else {
        return;
    };
    let one = [("API_MAX_CHECKS", "1"), ("API_MAX_SUBMISSIONS", "1")];
    let (api, program) = api_with_a_checker_that_hangs(&valkey.url(), &one);
    let client = submit(api.address);
    let checker = running_checker(&program);

    drop(client);

    assert_gone(&checker, "the checker outlived its client");
    let mut answer = String::new();
    submit(api.address).read_to_string(&mut answer).unwrap();
    assert!(answer.starts_with("HTTP/1.1 202 "), "{answer}");
    // Nothing of the submission that was given up.
    let entries: usize = valkey
        .connection()
        .await
        .xlen("slm-ocr:jobs")
        .await
        .unwrap();
    assert_eq!(entries, 1);
}

#[cfg(unix)]
#[test]
fn a_check_still_running_at_the_drain_deadline_is_killed() {
    let url = format!("redis://127.0.0.1:{}", support::free_port());
    let (mut api, program) = api_with_a_checker_that_hangs(&url, &[("API_SHUTDOWN_TIMEOUT", "1")]);
    let _client = submit(api.address);
    let checker = running_checker(&program);

    let asked = Instant::now();
    api.signal("TERM");

    assert_eq!(api.exit_status(Duration::from_secs(10)).code(), Some(0));
    let took = asked.elapsed();
    assert!(took >= Duration::from_secs(1), "{took:?}");
    assert_gone(&checker, "the checker outlived the API");
}

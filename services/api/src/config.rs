//! Configuration, from the `API_*` environment variables only. Every value is
//! checked here, so that a bad one stops the process at startup with a message
//! that names the variable. `docs/api.md` describes each.

use std::env::VarError;
use std::fmt;
use std::time::Duration;

use redis::IntoConnectionInfo;

/// The largest count of connections, submissions or checks at once.
const MAX_AT_ONCE: u32 = 10_000;

/// The API's configuration. `from_vars` is the only thing that checks it.
#[derive(Debug, Clone)]
pub struct Config {
    /// `API_LISTEN_ADDR`: where the API listens, as `host:port`.
    pub listen_addr: String,
    /// `API_METRICS_ADDR`: where the metrics are served, as `host:port`.
    pub metrics_addr: String,
    /// `API_SHUTDOWN_TIMEOUT`: the longest the requests in flight may take to
    /// finish once the API is told to stop.
    pub shutdown_timeout: Duration,
    /// `API_REDIS_URL`: the job store's server.
    pub redis_url: RedisUrl,
    /// `API_REDIS_POOL_SIZE`: the most connections to the job store.
    pub redis_pool_size: usize,
    /// `API_REDIS_POOL_TIMEOUT`: the longest wait for a connection.
    pub redis_pool_timeout: Duration,
    /// `API_REDIS_HIGH_WATER`: the share of the job store's `maxmemory` at
    /// which new documents are refused, over 0 and at most 1.
    pub redis_high_water: f64,
    /// `API_MAX_UNFINISHED`: the number of unfinished jobs at which new
    /// documents are refused.
    pub max_unfinished: u32,
    /// `API_MAX_SUBMISSIONS`: the most submissions read at once.
    pub max_submissions: usize,
    /// `API_BODY_TIMEOUT`: the longest a submission's body may take to arrive.
    pub body_timeout: Duration,
    /// `API_BODY_IDLE_TIMEOUT`: the longest a submission's body may go without
    /// any more of it arriving.
    pub body_idle_timeout: Duration,
    /// `API_SUBMISSION_WAIT`: the longest a submission waits for its turn.
    pub submission_wait: Duration,
    /// `API_KEY_PREFIX`: the start of every key in the job store.
    pub key_prefix: String,
    /// `API_JOB_TTL`: how long a job's keys last.
    pub job_ttl: Duration,
    /// `API_PAGE_LIMIT`: the most pages a PDF may have.
    pub page_limit: u32,
    /// `API_CHECK_TIMEOUT`: the longest a check of one document may take.
    pub check_timeout: Duration,
    /// `API_MAX_CHECKS`: the most documents checked at once.
    pub max_checks: usize,
    /// `API_CHECKER`: the checker's program.
    pub checker: String,
}

/// The URL of the job store's server, which may hold a password, so it is never
/// printed.
#[derive(Clone)]
pub struct RedisUrl(String);

impl RedisUrl {
    /// The URL itself, password and all.
    #[must_use]
    pub fn expose(&self) -> &str {
        &self.0
    }
}

impl fmt::Debug for RedisUrl {
    fn fmt(&self, formatter: &mut fmt::Formatter<'_>) -> fmt::Result {
        formatter.write_str("RedisUrl(..)")
    }
}

/// A variable whose value cannot be used.
#[derive(Debug, thiserror::Error)]
#[error("{variable}: {problem}")]
pub struct ConfigError {
    /// The variable's name.
    pub variable: &'static str,
    problem: String,
}

impl Config {
    /// Read the configuration from the process's environment.
    ///
    /// # Errors
    ///
    /// The first variable with a value that cannot be used.
    pub fn from_env() -> Result<Self, ConfigError> {
        Self::from_vars(|name| std::env::var(name))
    }

    /// Read the configuration through `var`, which answers like
    /// [`std::env::var`].
    ///
    /// # Errors
    ///
    /// The first variable with a value that cannot be used.
    pub fn from_vars(var: impl Fn(&str) -> Result<String, VarError>) -> Result<Self, ConfigError> {
        let vars = Vars(var);
        let cpus = std::thread::available_parallelism().map_or(1, std::num::NonZeroUsize::get);
        Ok(Self {
            listen_addr: vars.read("API_LISTEN_ADDR", listen_addr, || {
                "127.0.0.1:8080".to_owned()
            })?,
            metrics_addr: vars.read("API_METRICS_ADDR", listen_addr, || {
                "127.0.0.1:8082".to_owned()
            })?,
            shutdown_timeout: vars
                .read("API_SHUTDOWN_TIMEOUT", seconds, || Duration::from_secs(25))?,
            redis_url: vars.read("API_REDIS_URL", redis_url, || {
                RedisUrl("redis://127.0.0.1:16379".to_owned())
            })?,
            redis_pool_size: vars.read("API_REDIS_POOL_SIZE", at_once, || 16)?,
            redis_pool_timeout: vars
                .read("API_REDIS_POOL_TIMEOUT", seconds, || Duration::from_secs(5))?,
            redis_high_water: vars.read("API_REDIS_HIGH_WATER", share, || 0.8)?,
            max_unfinished: vars.read("API_MAX_UNFINISHED", positive, || 100)?,
            max_submissions: vars.read("API_MAX_SUBMISSIONS", at_once, || 32)?,
            body_timeout: vars.read("API_BODY_TIMEOUT", seconds, || Duration::from_secs(60))?,
            body_idle_timeout: vars
                .read("API_BODY_IDLE_TIMEOUT", seconds, || Duration::from_secs(10))?,
            submission_wait: vars
                .read("API_SUBMISSION_WAIT", seconds, || Duration::from_secs(10))?,
            key_prefix: vars.read("API_KEY_PREFIX", key_prefix, || "slm-ocr".to_owned())?,
            job_ttl: vars.read("API_JOB_TTL", seconds, || Duration::from_hours(24))?,
            page_limit: vars.read("API_PAGE_LIMIT", positive, || 500)?,
            check_timeout: vars.read("API_CHECK_TIMEOUT", seconds, || Duration::from_secs(10))?,
            max_checks: vars.read("API_MAX_CHECKS", at_once, || cpus)?,
            checker: vars.read("API_CHECKER", program, || {
                "slm-ocr-check-document".to_owned()
            })?,
        })
    }
}

struct Vars<F>(F);

impl<F: Fn(&str) -> Result<String, VarError>> Vars<F> {
    /// The value of `variable` as `parse` reads it, or `default` when it is
    /// unset.
    fn read<T>(
        &self,
        variable: &'static str,
        parse: fn(&str) -> Result<T, String>,
        default: impl FnOnce() -> T,
    ) -> Result<T, ConfigError> {
        let error = |problem| ConfigError { variable, problem };
        match (self.0)(variable) {
            Ok(value) => parse(&value).map_err(error),
            Err(VarError::NotPresent) => Ok(default()),
            Err(VarError::NotUnicode(_)) => Err(error("is not valid Unicode".to_owned())),
        }
    }
}

fn listen_addr(value: &str) -> Result<String, String> {
    match value.rsplit_once(':') {
        Some((host, port)) if !host.is_empty() && port.parse::<u16>().is_ok() => {
            Ok(value.to_owned())
        }
        _ => Err(format!(
            "{value:?} is not a host and a port, as in 127.0.0.1:8080"
        )),
    }
}

// The messages never quote the value: it may hold a password.
fn redis_url(value: &str) -> Result<RedisUrl, String> {
    match value.into_connection_info() {
        Ok(_) => Ok(RedisUrl(value.to_owned())),
        Err(error) => Err(format!(
            "is not a URL of a Redis-compatible server that this build can reach, as in \
             redis://host:6379 ({error})"
        )),
    }
}

fn positive(value: &str) -> Result<u32, String> {
    match value.parse::<u32>() {
        Ok(number) if number > 0 => Ok(number),
        _ => Err(format!(
            "{value:?} is not a whole number from 1 to {}",
            u32::MAX
        )),
    }
}

fn seconds(value: &str) -> Result<Duration, String> {
    match value.parse::<u32>() {
        Ok(seconds) if seconds > 0 => Ok(Duration::from_secs(seconds.into())),
        _ => Err(format!(
            "{value:?} is not a whole number of seconds, 1 or more"
        )),
    }
}

fn share(value: &str) -> Result<f64, String> {
    match value.parse::<f64>() {
        Ok(share) if share > 0.0 && share <= 1.0 => Ok(share),
        _ => Err(format!(
            "{value:?} is not a number over 0 and at most 1, as in 0.8"
        )),
    }
}

fn at_once(value: &str) -> Result<usize, String> {
    match value.parse::<u32>() {
        Ok(number @ 1..=MAX_AT_ONCE) => Ok(number as usize),
        _ => Err(format!(
            "{value:?} is not a whole number from 1 to {MAX_AT_ONCE}"
        )),
    }
}

fn key_prefix(value: &str) -> Result<String, String> {
    let allowed = |byte: u8| byte.is_ascii_alphanumeric() || b"_.:-".contains(&byte);
    if !value.is_empty() && value.bytes().all(allowed) {
        Ok(value.to_owned())
    } else {
        Err(format!(
            "{value:?} is not one or more of the letters A to Z, digits, `_`, `.`, `:` and `-`"
        ))
    }
}

fn program(value: &str) -> Result<String, String> {
    if value.is_empty() {
        Err("is empty, and names a program".to_owned())
    } else {
        Ok(value.to_owned())
    }
}

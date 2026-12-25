//! The `API_*` variables: their defaults, and that a bad value of any of them is
//! an error that names it.

use std::collections::HashMap;
use std::env::VarError;
use std::ffi::OsString;
use std::time::Duration;

use slm_ocr_api::config::{Config, ConfigError};

fn config(vars: &[(&str, &str)]) -> Result<Config, ConfigError> {
    let vars: HashMap<&str, &str> = vars.iter().copied().collect();
    Config::from_vars(|name| {
        vars.get(name)
            .map(|value| (*value).to_owned())
            .ok_or(VarError::NotPresent)
    })
}

/// Every variable, with values that must be refused.
const INVALID: &[(&str, &[&str])] = &[
    (
        "API_LISTEN_ADDR",
        &["", "localhost", ":8080", "127.0.0.1:", "127.0.0.1:65536"],
    ),
    (
        "API_METRICS_ADDR",
        &["", "localhost", ":8082", "127.0.0.1:", "127.0.0.1:65536"],
    ),
    ("API_SHUTDOWN_TIMEOUT", &["", "0", "soon"]),
    (
        "API_REDIS_URL",
        &[
            "",
            "127.0.0.1:6379",
            "http://127.0.0.1:6379",
            "rediss://127.0.0.1:6379",
            "redis://127.0.0.1:6379/nine",
        ],
    ),
    ("API_REDIS_POOL_SIZE", &["", "0", "-1", "four", "10001"]),
    ("API_REDIS_POOL_TIMEOUT", &["", "0", "-5", "1.5", "5s"]),
    (
        "API_REDIS_HIGH_WATER",
        &["", "0", "-0.5", "1.01", "80%", "nan", "inf"],
    ),
    ("API_MAX_UNFINISHED", &["", "0", "-1", "many", "4294967296"]),
    ("API_MAX_SUBMISSIONS", &["", "0", "many", "10001"]),
    ("API_BODY_TIMEOUT", &["", "0", "1m"]),
    ("API_BODY_IDLE_TIMEOUT", &["", "0", "1.5", "10s"]),
    ("API_SUBMISSION_WAIT", &["", "0", "-1", "soon"]),
    ("API_KEY_PREFIX", &["", "slm ocr", "slm\n", "préfixe"]),
    ("API_JOB_TTL", &["", "0", "24h", "4294967296"]),
    ("API_PAGE_LIMIT", &["", "0", "-500"]),
    ("API_CHECK_TIMEOUT", &["", "0", "ten"]),
    ("API_MAX_CHECKS", &["", "0", "10001"]),
    ("API_CHECKER", &[""]),
];

#[test]
fn every_variable_refuses_an_invalid_value_and_is_named() {
    for (variable, values) in INVALID {
        for value in *values {
            let error = config(&[(variable, value)])
                .expect_err(&format!("{variable}={value:?} was accepted"));
            assert!(
                error.to_string().contains(variable),
                "{variable}={value:?}: {error}"
            );
        }
    }
}

#[test]
fn every_variable_refuses_a_value_that_is_not_unicode() {
    for (variable, _) in INVALID {
        let error = Config::from_vars(|name| {
            if name == *variable {
                Err(VarError::NotUnicode(OsString::from("x")))
            } else {
                Err(VarError::NotPresent)
            }
        })
        .expect_err(&format!("{variable} was accepted"));
        assert!(error.to_string().contains(variable), "{variable}: {error}");
    }
}

#[test]
fn unset_variables_select_the_defaults() {
    let config = config(&[]).unwrap();

    assert_eq!(config.listen_addr, "127.0.0.1:8080");
    assert_eq!(config.metrics_addr, "127.0.0.1:8082");
    assert_eq!(config.shutdown_timeout, Duration::from_secs(25));
    assert_eq!(config.redis_url.expose(), "redis://127.0.0.1:16379");
    assert_eq!(config.redis_pool_size, 16);
    assert_eq!(config.redis_pool_timeout, Duration::from_secs(5));
    assert!((config.redis_high_water - 0.8).abs() < f64::EPSILON);
    assert_eq!(config.max_unfinished, 100);
    assert_eq!(config.max_submissions, 32);
    assert_eq!(config.body_timeout, Duration::from_secs(60));
    assert_eq!(config.body_idle_timeout, Duration::from_secs(10));
    assert_eq!(config.submission_wait, Duration::from_secs(10));
    assert_eq!(config.key_prefix, "slm-ocr");
    assert_eq!(config.job_ttl, Duration::from_hours(24));
    assert_eq!(config.page_limit, 500);
    assert_eq!(config.check_timeout, Duration::from_secs(10));
    let cpus = std::thread::available_parallelism().unwrap().get();
    assert_eq!(config.max_checks, cpus);
    assert_eq!(config.checker, "slm-ocr-check-document");
}

#[test]
fn set_variables_are_used() {
    let config = config(&[
        ("API_LISTEN_ADDR", "[::]:9000"),
        ("API_METRICS_ADDR", "0.0.0.0:9001"),
        ("API_SHUTDOWN_TIMEOUT", "7"),
        ("API_REDIS_URL", "redis://:secret@jobs.internal:6380/2"),
        ("API_REDIS_POOL_SIZE", "4"),
        ("API_REDIS_POOL_TIMEOUT", "1"),
        ("API_REDIS_HIGH_WATER", "1"),
        ("API_MAX_UNFINISHED", "20000"),
        ("API_MAX_SUBMISSIONS", "8"),
        ("API_BODY_TIMEOUT", "30"),
        ("API_BODY_IDLE_TIMEOUT", "4"),
        ("API_SUBMISSION_WAIT", "6"),
        ("API_KEY_PREFIX", "test:ocr_2.a-b"),
        ("API_JOB_TTL", "600"),
        ("API_PAGE_LIMIT", "20"),
        ("API_CHECK_TIMEOUT", "3"),
        ("API_MAX_CHECKS", "2"),
        ("API_CHECKER", "/opt/checker"),
    ])
    .unwrap();

    assert_eq!(config.listen_addr, "[::]:9000");
    assert_eq!(config.metrics_addr, "0.0.0.0:9001");
    assert_eq!(config.shutdown_timeout, Duration::from_secs(7));
    assert_eq!(
        config.redis_url.expose(),
        "redis://:secret@jobs.internal:6380/2"
    );
    assert_eq!(config.redis_pool_size, 4);
    assert_eq!(config.redis_pool_timeout, Duration::from_secs(1));
    assert!((config.redis_high_water - 1.0).abs() < f64::EPSILON);
    assert_eq!(config.max_unfinished, 20_000);
    assert_eq!(config.max_submissions, 8);
    assert_eq!(config.body_timeout, Duration::from_secs(30));
    assert_eq!(config.body_idle_timeout, Duration::from_secs(4));
    assert_eq!(config.submission_wait, Duration::from_secs(6));
    assert_eq!(config.key_prefix, "test:ocr_2.a-b");
    assert_eq!(config.job_ttl, Duration::from_secs(600));
    assert_eq!(config.page_limit, 20);
    assert_eq!(config.check_timeout, Duration::from_secs(3));
    assert_eq!(config.max_checks, 2);
    assert_eq!(config.checker, "/opt/checker");
}

#[test]
fn a_password_in_the_url_is_never_printed() {
    let good = config(&[("API_REDIS_URL", "redis://:hunter2@localhost:6379")]).unwrap();
    assert!(!format!("{good:?}").contains("hunter2"));

    let bad = config(&[("API_REDIS_URL", "redis://:hunter2@localhost:6379/x")]).unwrap_err();
    assert!(!bad.to_string().contains("hunter2"), "{bad}");
    assert!(!format!("{bad:?}").contains("hunter2"), "{bad:?}");
}

//! Serve the API, and its metrics on a listener of their own, configured by the
//! `API_*` variables, until SIGTERM or SIGINT.

use std::future::IntoFuture;
use std::process::ExitCode;

use slm_ocr_api::checks::Checker;
use slm_ocr_api::config::Config;
use slm_ocr_api::metrics::{self, Metrics};
use slm_ocr_api::store::JobStore;
use slm_ocr_api::{health, logging};
use tokio::net::TcpListener;
use tokio::sync::oneshot;

#[tokio::main]
async fn main() -> ExitCode {
    // The only subscriber the process sets.
    let _ = tracing::subscriber::set_global_default(logging::subscriber(std::io::stdout));
    match run().await {
        Ok(()) => ExitCode::SUCCESS,
        Err(error) => {
            tracing::error!(error = %error, "the API cannot run");
            ExitCode::FAILURE
        }
    }
}

async fn run() -> Result<(), Box<dyn std::error::Error>> {
    let config = Config::from_env()?;
    let store = JobStore::new(&config)?;
    // Before any checker runs, which is in a process group of its own and so is
    // left running by a signal that ends the API at once, and before the address
    // is announced, so that no signal to stop is missed.
    let mut stop = Box::pin(stop_signal()?);

    // A checker that cannot work stops the API now, and does not wait for a
    // client's document.
    let checker = Checker::new(&config);
    tokio::select! {
        probed = checker.probe() => probed?,
        // Dropping the check kills its checker.
        () = &mut stop => {
            tracing::info!("stopped");
            return Ok(());
        }
    }

    // The consumer group, so that the API and the worker need not start in
    // order. Without a server the API still starts: `/readyz` creates the group
    // once there is one.
    if let Err(error) = health::check(&store).await {
        tracing::warn!(error = %error, "the job store is not ready yet");
    }

    // Before the API listens, and until it has drained.
    let counted = Metrics::new();
    let listener = listen("API_METRICS_ADDR", &config.metrics_addr).await?;
    tracing::info!(address = %listener.local_addr()?, "serving metrics");
    let scraped = tokio::spawn(metrics::serve(listener, counted.clone(), store.clone()));

    let listener = listen("API_LISTEN_ADDR", &config.listen_addr).await?;
    tracing::info!(address = %listener.local_addr()?, "listening");

    // On the signal, no more connections are taken, and the requests in flight
    // are finished, but not past the drain's deadline: one that stalls would
    // otherwise hold the process until it is killed.
    let (signalled, signal) = oneshot::channel();
    let router = slm_ocr_api::router(&config, store, checker, &counted);
    let serving = axum::serve(listener, router).with_graceful_shutdown(async move {
        stop.await;
        let _ = signalled.send(());
    });
    let deadline = async {
        if signal.await.is_ok() {
            tokio::time::sleep(config.shutdown_timeout).await;
        } else {
            std::future::pending::<()>().await;
        }
    };
    tokio::select! {
        served = serving.into_future() => served?,
        () = deadline => tracing::warn!("requests were still open at the drain deadline"),
    }
    scraped.abort();
    tracing::info!("stopped");
    Ok(())
}

/// Listen on `address`, which `variable` holds.
async fn listen(variable: &str, address: &str) -> Result<TcpListener, String> {
    TcpListener::bind(address)
        .await
        .map_err(|error| format!("{variable}: cannot listen on {address}: {error}"))
}

/// A future that ends when the process is told to stop.
#[cfg(unix)]
fn stop_signal() -> std::io::Result<impl Future<Output = ()>> {
    use tokio::signal::unix::{SignalKind, signal};

    let mut terminate = signal(SignalKind::terminate())?;
    let mut interrupt = signal(SignalKind::interrupt())?;
    Ok(async move {
        let name = tokio::select! {
            _ = terminate.recv() => "SIGTERM",
            _ = interrupt.recv() => "SIGINT",
        };
        tracing::info!("{name} received, finishing the requests in flight");
    })
}

/// Windows, a development platform only, has no SIGTERM: Ctrl-C stops the API.
#[cfg(not(unix))]
fn stop_signal() -> std::io::Result<impl Future<Output = ()>> {
    Ok(async {
        let _ = tokio::signal::ctrl_c().await;
    })
}

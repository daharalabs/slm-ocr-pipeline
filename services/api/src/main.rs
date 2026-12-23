//! Serve the API, configured by the `API_*` variables, until SIGTERM.

use std::future::IntoFuture;
use std::process::ExitCode;

use slm_ocr_api::checks::Checker;
use slm_ocr_api::config::Config;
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

    // A checker that cannot work stops the API now, and does not wait for a
    // client's document.
    Checker::new(&config).probe().await?;

    // The consumer group, so that the API and the worker need not start in
    // order. Without a server the API still starts: `/readyz` creates the group
    // once there is one.
    if let Err(error) = health::check(&store).await {
        tracing::warn!(error = %error, "the job store is not ready yet");
    }

    let listener = TcpListener::bind(&config.listen_addr)
        .await
        .map_err(|error| {
            format!(
                "API_LISTEN_ADDR: cannot listen on {}: {error}",
                config.listen_addr
            )
        })?;
    // Before the address is announced, so that SIGTERM is never missed.
    let stop = stop_signal()?;
    tracing::info!(address = %listener.local_addr()?, "listening");

    // On the signal, no more connections are taken, and the requests in flight
    // are finished, but not past the drain's deadline: one that stalls would
    // otherwise hold the process until it is killed.
    let (signalled, signal) = oneshot::channel();
    let serving =
        axum::serve(listener, slm_ocr_api::router(store)).with_graceful_shutdown(async move {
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
    tracing::info!("stopped");
    Ok(())
}

/// A future that ends when the process is told to stop.
#[cfg(unix)]
fn stop_signal() -> std::io::Result<impl Future<Output = ()>> {
    use tokio::signal::unix::{SignalKind, signal};

    let mut terminate = signal(SignalKind::terminate())?;
    Ok(async move {
        terminate.recv().await;
        tracing::info!("SIGTERM received, finishing the requests in flight");
    })
}

/// Windows, a development platform only, has no SIGTERM: Ctrl-C stops the API.
#[cfg(not(unix))]
fn stop_signal() -> std::io::Result<impl Future<Output = ()>> {
    Ok(async {
        let _ = tokio::signal::ctrl_c().await;
    })
}

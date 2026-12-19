//! Serve the API on `API_LISTEN_ADDR`, or `127.0.0.1:8080` when it is unset.

use std::env::VarError;
use std::io::{Error, ErrorKind, Result};

const LISTEN_ADDR_VAR: &str = "API_LISTEN_ADDR";
const DEFAULT_LISTEN_ADDR: &str = "127.0.0.1:8080";

/// Choose the address to listen on from the value of `API_LISTEN_ADDR`.
///
/// An unset variable selects the default; a value that is not valid Unicode is
/// an error rather than a silent fallback.
fn listen_addr(var: std::result::Result<String, VarError>) -> Result<String> {
    match var {
        Ok(addr) => Ok(addr),
        Err(VarError::NotPresent) => Ok(DEFAULT_LISTEN_ADDR.to_owned()),
        Err(VarError::NotUnicode(_)) => Err(Error::new(
            ErrorKind::InvalidInput,
            format!("{LISTEN_ADDR_VAR} is not valid Unicode"),
        )),
    }
}

#[tokio::main]
async fn main() -> Result<()> {
    let addr = listen_addr(std::env::var(LISTEN_ADDR_VAR))?;
    let listener = tokio::net::TcpListener::bind(&addr)
        .await
        .map_err(|err| Error::new(err.kind(), format!("cannot listen on {addr}: {err}")))?;
    eprintln!("listening on {}", listener.local_addr()?);
    axum::serve(listener, slm_ocr_api::router()).await
}

#[cfg(test)]
mod tests {
    use std::ffi::OsString;

    use super::*;

    #[test]
    fn unset_selects_the_default() {
        let addr = listen_addr(Err(VarError::NotPresent)).unwrap();
        assert_eq!(addr, DEFAULT_LISTEN_ADDR);
    }

    #[test]
    fn a_set_value_is_used_as_given() {
        let addr = listen_addr(Ok("0.0.0.0:9000".to_owned())).unwrap();
        assert_eq!(addr, "0.0.0.0:9000");
    }

    #[test]
    fn a_value_that_is_not_unicode_is_an_error_naming_the_variable() {
        let err = listen_addr(Err(VarError::NotUnicode(OsString::new()))).unwrap_err();
        assert_eq!(err.kind(), ErrorKind::InvalidInput);
        assert!(err.to_string().contains(LISTEN_ADDR_VAR));
    }
}

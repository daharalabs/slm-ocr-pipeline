//! Holds a response to `contracts/openapi.yaml`: its status and media type are
//! ones the operation lists, and its body satisfies the schema given for them.

use std::path::PathBuf;

use serde_json::{Value, json};

/// Panic unless `method` (in lower case) on the path `template`, such as
/// `/v1/jobs/{job_id}`, may answer `status` with `body` as `content_type`.
#[track_caller]
pub fn assert_conforms(method: &str, template: &str, status: u16, content_type: &str, body: &[u8]) {
    let violations = violations(method, template, status, content_type, body);
    assert!(
        violations.is_empty(),
        "{}\n{violations:#?}",
        String::from_utf8_lossy(body)
    );
}

/// Where `body` breaks the schema the contract gives that answer.
///
/// # Panics
///
/// The contract lists no such answer, or `body` is not JSON.
pub fn violations(
    method: &str,
    template: &str,
    status: u16,
    content_type: &str,
    body: &[u8],
) -> Vec<String> {
    let openapi = openapi();
    let operation = &openapi["paths"][template][method];
    assert!(
        operation.is_object(),
        "no {method} {template} in the contract"
    );
    let mut response = &operation["responses"][status.to_string()];
    if let Some(name) = response["$ref"].as_str() {
        response = openapi
            .pointer(name.trim_start_matches('#'))
            .unwrap_or_else(|| panic!("{name} is not in the contract"));
    }
    let schema = &response["content"][content_type]["schema"];
    assert!(
        schema.is_object(),
        "{method} {template} has no {status} {content_type} response"
    );
    // The one reference to another file.
    let root = if schema["$ref"] == "result.v1.schema.json" {
        serde_json::from_str(&read("result.v1.schema.json")).unwrap()
    } else {
        json!({"allOf": [schema], "components": openapi["components"]})
    };
    let validator = jsonschema::options()
        .with_draft(jsonschema::Draft::Draft202012)
        // `date-time` is only an annotation otherwise.
        .should_validate_formats(true)
        .build(&root)
        .unwrap();
    let instance: Value = serde_json::from_slice(body).unwrap();
    validator
        .iter_errors(&instance)
        .map(|error| format!("{}: {error}", error.instance_path()))
        .collect()
}

fn openapi() -> Value {
    yaml_serde::from_str(&read("openapi.yaml")).unwrap()
}

fn read(name: &str) -> String {
    let path = PathBuf::from(env!("CARGO_MANIFEST_DIR"))
        .join("../../contracts")
        .join(name);
    std::fs::read_to_string(&path).unwrap_or_else(|error| panic!("{}: {error}", path.display()))
}

use std::collections::{HashMap, HashSet};

use serde::Deserialize;
use serde_json::{Map, Value};
use thiserror::Error;
use uuid::Uuid;

const MAX_DATAFLOW_DEPTH: usize = 64;
const MAX_RESOLVED_INPUT_BYTES: usize = 1_048_576;

#[derive(Clone, Debug, Deserialize, PartialEq, Eq)]
#[serde(deny_unknown_fields)]
struct ReferenceEnvelope {
    version: u8,
    source: ReferenceSource,
    #[serde(default)]
    expected_type: Option<ExpectedType>,
}

#[derive(Clone, Debug, Deserialize, PartialEq, Eq)]
#[serde(tag = "kind", rename_all = "snake_case", deny_unknown_fields)]
enum ReferenceSource {
    WorkflowInput { path: Vec<String> },
    StepOutput { step_id: Uuid, path: Vec<String> },
}

#[derive(Clone, Copy, Debug, Deserialize, PartialEq, Eq)]
#[serde(rename_all = "snake_case")]
enum ExpectedType {
    Null,
    Boolean,
    Number,
    String,
    Array,
    Object,
}

impl ExpectedType {
    fn matches(self, value: &Value) -> bool {
        matches!(
            (self, value),
            (Self::Null, Value::Null)
                | (Self::Boolean, Value::Bool(_))
                | (Self::Number, Value::Number(_))
                | (Self::String, Value::String(_))
                | (Self::Array, Value::Array(_))
                | (Self::Object, Value::Object(_))
        )
    }
}

#[derive(Debug, Error, PartialEq, Eq)]
pub(crate) enum DataflowError {
    #[error("invalid data reference")]
    InvalidReference,
    #[error("unsupported data reference version")]
    UnsupportedVersion,
    #[error("data reference points outside the workflow input or direct dependencies")]
    UnauthorizedSource,
    #[error("data reference value is missing")]
    MissingValue,
    #[error("data reference value has the wrong type")]
    TypeMismatch,
    #[error("resolved step input exceeds the 1 MiB limit")]
    InputTooLarge,
    #[error("step input exceeds maximum JSON nesting depth")]
    TooDeep,
}

/// Validates explicit v1 reference objects. Ordinary JSON, including strings,
/// is never interpreted as a reference.
pub(crate) fn validate_input_bindings(
    input: &Value,
    workflow_input: &Value,
    direct_dependencies: &HashSet<Uuid>,
) -> Result<(), DataflowError> {
    walk_bindings(input, 0, &mut |binding| match &binding.source {
        ReferenceSource::WorkflowInput { path } => {
            let value = value_at_path(workflow_input, path)?;
            validate_expected_type(binding.expected_type, value)
        }
        ReferenceSource::StepOutput { step_id, .. } => {
            if direct_dependencies.contains(step_id) {
                Ok(())
            } else {
                Err(DataflowError::UnauthorizedSource)
            }
        }
    })
}

/// Resolves references against values from the same durable workflow run.
pub(crate) fn resolve_input(
    input: &Value,
    workflow_input: &Value,
    completed_dependency_outputs: &HashMap<Uuid, Value>,
    direct_dependencies: &HashSet<Uuid>,
) -> Result<Value, DataflowError> {
    let resolved = resolve_value(
        input,
        workflow_input,
        completed_dependency_outputs,
        direct_dependencies,
        0,
    )?;
    let size = serde_json::to_vec(&resolved)
        .map_err(|_| DataflowError::InvalidReference)?
        .len();
    if size > MAX_RESOLVED_INPUT_BYTES {
        return Err(DataflowError::InputTooLarge);
    }
    Ok(resolved)
}

fn resolve_value(
    value: &Value,
    workflow_input: &Value,
    outputs: &HashMap<Uuid, Value>,
    direct_dependencies: &HashSet<Uuid>,
    depth: usize,
) -> Result<Value, DataflowError> {
    if depth > MAX_DATAFLOW_DEPTH {
        return Err(DataflowError::TooDeep);
    }
    match value {
        Value::Object(object) if object.contains_key("$agentrix_ref") => {
            let binding = parse_envelope(object)?;
            let resolved = match &binding.source {
                ReferenceSource::WorkflowInput { path } => value_at_path(workflow_input, path)?,
                ReferenceSource::StepOutput { step_id, path } => {
                    if !direct_dependencies.contains(step_id) {
                        return Err(DataflowError::UnauthorizedSource);
                    }
                    let output = outputs.get(step_id).ok_or(DataflowError::MissingValue)?;
                    value_at_path(output, path)?
                }
            };
            validate_expected_type(binding.expected_type, resolved)?;
            Ok(resolved.clone())
        }
        Value::Object(object) => {
            let mut result = Map::with_capacity(object.len());
            for (key, nested) in object {
                result.insert(
                    key.clone(),
                    resolve_value(
                        nested,
                        workflow_input,
                        outputs,
                        direct_dependencies,
                        depth + 1,
                    )?,
                );
            }
            Ok(Value::Object(result))
        }
        Value::Array(values) => values
            .iter()
            .map(|nested| {
                resolve_value(
                    nested,
                    workflow_input,
                    outputs,
                    direct_dependencies,
                    depth + 1,
                )
            })
            .collect::<Result<Vec<_>, _>>()
            .map(Value::Array),
        literal => Ok(literal.clone()),
    }
}

fn walk_bindings(
    value: &Value,
    depth: usize,
    visit: &mut impl FnMut(&ReferenceEnvelope) -> Result<(), DataflowError>,
) -> Result<(), DataflowError> {
    if depth > MAX_DATAFLOW_DEPTH {
        return Err(DataflowError::TooDeep);
    }
    match value {
        Value::Object(object) if object.contains_key("$agentrix_ref") => {
            visit(&parse_envelope(object)?)
        }
        Value::Object(object) => object
            .values()
            .try_for_each(|nested| walk_bindings(nested, depth + 1, visit)),
        Value::Array(values) => values
            .iter()
            .try_for_each(|nested| walk_bindings(nested, depth + 1, visit)),
        _ => Ok(()),
    }
}

fn parse_envelope(object: &Map<String, Value>) -> Result<ReferenceEnvelope, DataflowError> {
    if object.len() != 1 {
        return Err(DataflowError::InvalidReference);
    }
    let value = object
        .get("$agentrix_ref")
        .ok_or(DataflowError::InvalidReference)?;
    let binding: ReferenceEnvelope =
        serde_json::from_value(value.clone()).map_err(|_| DataflowError::InvalidReference)?;
    if binding.version != 1 {
        return Err(DataflowError::UnsupportedVersion);
    }
    Ok(binding)
}

fn value_at_path<'a>(value: &'a Value, path: &[String]) -> Result<&'a Value, DataflowError> {
    path.iter()
        .try_fold(value, |current, segment| match current {
            Value::Object(object) => object.get(segment).ok_or(DataflowError::MissingValue),
            Value::Array(array) => segment
                .parse::<usize>()
                .ok()
                .and_then(|index| array.get(index))
                .ok_or(DataflowError::MissingValue),
            _ => Err(DataflowError::MissingValue),
        })
}

fn validate_expected_type(
    expected: Option<ExpectedType>,
    value: &Value,
) -> Result<(), DataflowError> {
    if expected.is_some_and(|kind| !kind.matches(value)) {
        return Err(DataflowError::TypeMismatch);
    }
    Ok(())
}

#[cfg(test)]
mod tests {
    use super::*;
    use serde_json::json;

    fn workflow_ref(path: &[&str], expected_type: &str) -> Value {
        json!({"$agentrix_ref": {
            "version": 1,
            "source": {"kind": "workflow_input", "path": path},
            "expected_type": expected_type
        }})
    }

    fn output_ref(step_id: Uuid, path: &[&str]) -> Value {
        json!({"$agentrix_ref": {
            "version": 1,
            "source": {"kind": "step_output", "step_id": step_id, "path": path}
        }})
    }

    #[test]
    fn resolves_structured_workflow_input_and_dependency_output() {
        let prerequisite = Uuid::new_v4();
        let dependencies = HashSet::from([prerequisite]);
        let outputs = HashMap::from([(prerequisite, json!({"passages": ["evidence"]}))]);
        let input = json!({
            "question": workflow_ref(&["question"], "string"),
            "context": output_ref(prerequisite, &["passages"]),
            "literal": "{{nodes.old.output}}"
        });

        let resolved = resolve_input(
            &input,
            &json!({"question": "what is supported?"}),
            &outputs,
            &dependencies,
        )
        .unwrap();

        assert_eq!(
            resolved,
            json!({
                "question": "what is supported?",
                "context": ["evidence"],
                "literal": "{{nodes.old.output}}"
            })
        );
    }

    #[test]
    fn validates_workflow_input_path_and_direct_dependency_boundary() {
        let dependency = Uuid::new_v4();
        let dependencies = HashSet::from([dependency]);
        let input = json!({
            "question": workflow_ref(&["question"], "string"),
            "passages": output_ref(dependency, &["passages"])
        });
        assert!(validate_input_bindings(&input, &json!({"question": "q"}), &dependencies).is_ok());

        let other = Uuid::new_v4();
        assert_eq!(
            validate_input_bindings(
                &json!({"passages": output_ref(other, &["passages"])}),
                &json!({}),
                &dependencies,
            ),
            Err(DataflowError::UnauthorizedSource)
        );
    }

    #[test]
    fn rejects_unknown_versions_malformed_markers_missing_paths_and_type_mismatch() {
        let unknown_version = json!({"$agentrix_ref": {
            "version": 2,
            "source": {"kind": "workflow_input", "path": ["question"]}
        }});
        assert_eq!(
            resolve_input(
                &unknown_version,
                &json!({"question":"q"}),
                &HashMap::new(),
                &HashSet::new()
            ),
            Err(DataflowError::UnsupportedVersion)
        );
        assert_eq!(
            resolve_input(
                &json!({"$agentrix_ref": {"version": 1, "source": {"kind":"workflow_input","path":[]}, "extra":true}}),
                &json!({}),
                &HashMap::new(),
                &HashSet::new()
            ),
            Err(DataflowError::InvalidReference)
        );
        assert_eq!(
            resolve_input(
                &workflow_ref(&["absent"], "string"),
                &json!({}),
                &HashMap::new(),
                &HashSet::new()
            ),
            Err(DataflowError::MissingValue)
        );
        assert_eq!(
            resolve_input(
                &workflow_ref(&["question"], "array"),
                &json!({"question":"q"}),
                &HashMap::new(),
                &HashSet::new()
            ),
            Err(DataflowError::TypeMismatch)
        );
    }

    #[test]
    fn legacy_strings_and_unmarked_objects_remain_literal() {
        let input = json!({"text":"{{workflow.input.question}}", "metadata":{"ref":"literal"}});
        assert_eq!(
            resolve_input(&input, &json!({}), &HashMap::new(), &HashSet::new()).unwrap(),
            input
        );
    }
}

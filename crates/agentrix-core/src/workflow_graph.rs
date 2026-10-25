use std::collections::{HashMap, HashSet, VecDeque};

use thiserror::Error;

use crate::StepId;

#[derive(Debug, Error, PartialEq, Eq)]
pub enum WorkflowGraphError {
    #[error("workflow graph contains a duplicate node")]
    DuplicateNode,
    #[error("workflow graph contains a missing dependency")]
    MissingDependency,
    #[error("workflow graph contains a self-dependency")]
    SelfDependency,
    #[error("workflow graph contains a duplicate edge")]
    DuplicateEdge,
    #[error("workflow graph contains a cycle")]
    Cycle,
}

/// Validates node identities and dependency edges, then checks that the graph is acyclic.
pub fn validate_dependency_graph(
    nodes: &[(StepId, Vec<StepId>)],
) -> Result<(), WorkflowGraphError> {
    let mut indegrees = HashMap::with_capacity(nodes.len());
    for (node, _) in nodes {
        if indegrees.insert(*node, 0usize).is_some() {
            return Err(WorkflowGraphError::DuplicateNode);
        }
    }

    let mut dependents: HashMap<StepId, Vec<StepId>> = HashMap::with_capacity(nodes.len());
    for (node, dependencies) in nodes {
        let mut seen_dependencies = HashSet::with_capacity(dependencies.len());
        for dependency in dependencies {
            if dependency == node {
                return Err(WorkflowGraphError::SelfDependency);
            }
            if !seen_dependencies.insert(*dependency) {
                return Err(WorkflowGraphError::DuplicateEdge);
            }
            if !indegrees.contains_key(dependency) {
                return Err(WorkflowGraphError::MissingDependency);
            }
            let degree = indegrees
                .get_mut(node)
                .expect("nodes were checked for duplicates above");
            *degree += 1;
            dependents.entry(*dependency).or_default().push(*node);
        }
    }

    let mut ready: VecDeque<_> = indegrees
        .iter()
        .filter_map(|(node, degree)| (*degree == 0).then_some(*node))
        .collect();
    let mut visited = 0usize;
    while let Some(node) = ready.pop_front() {
        visited += 1;
        if let Some(children) = dependents.get(&node) {
            for child in children {
                let degree = indegrees
                    .get_mut(child)
                    .expect("dependents are built only for known nodes");
                *degree -= 1;
                if *degree == 0 {
                    ready.push_back(*child);
                }
            }
        }
    }

    if visited == nodes.len() {
        Ok(())
    } else {
        Err(WorkflowGraphError::Cycle)
    }
}

#[cfg(test)]
mod tests {
    use super::{WorkflowGraphError, validate_dependency_graph};
    use crate::StepId;

    fn step() -> StepId {
        StepId::new()
    }

    #[test]
    fn accepts_a_valid_chain() {
        let first = step();
        let second = step();
        let third = step();

        assert_eq!(
            validate_dependency_graph(&[
                (first, vec![]),
                (second, vec![first]),
                (third, vec![second]),
            ]),
            Ok(())
        );
    }

    #[test]
    fn accepts_a_valid_multi_root_dag() {
        let left = step();
        let right = step();
        let join = step();

        assert_eq!(
            validate_dependency_graph(&[
                (left, vec![]),
                (right, vec![]),
                (join, vec![left, right]),
            ]),
            Ok(())
        );
    }

    #[test]
    fn rejects_duplicate_node_ids() {
        let duplicate = step();
        assert_eq!(
            validate_dependency_graph(&[(duplicate, vec![]), (duplicate, vec![])]),
            Err(WorkflowGraphError::DuplicateNode)
        );
    }

    #[test]
    fn rejects_missing_dependencies() {
        assert_eq!(
            validate_dependency_graph(&[(step(), vec![step()])]),
            Err(WorkflowGraphError::MissingDependency)
        );
    }

    #[test]
    fn rejects_self_dependencies() {
        let node = step();
        assert_eq!(
            validate_dependency_graph(&[(node, vec![node])]),
            Err(WorkflowGraphError::SelfDependency)
        );
    }

    #[test]
    fn rejects_duplicate_edges() {
        let root = step();
        let child = step();
        assert_eq!(
            validate_dependency_graph(&[(root, vec![]), (child, vec![root, root])]),
            Err(WorkflowGraphError::DuplicateEdge)
        );
    }

    #[test]
    fn rejects_cycles() {
        let first = step();
        let second = step();
        let third = step();
        assert_eq!(
            validate_dependency_graph(&[
                (first, vec![third]),
                (second, vec![first]),
                (third, vec![second]),
            ]),
            Err(WorkflowGraphError::Cycle)
        );
    }
}

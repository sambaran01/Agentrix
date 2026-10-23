fn main() {
    println!("cargo:rerun-if-changed=migrations/0001_workflow_state.sql");
}

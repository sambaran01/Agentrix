use std::{env, str::FromStr};

use agentrix_coordinator::persistence::WorkflowRepository;
use sqlx::{PgPool, postgres::PgConnectOptions, postgres::PgPoolOptions};
use uuid::Uuid;

pub struct TestDatabase {
    admin_pool: PgPool,
    schema: String,
    pub repository: WorkflowRepository,
    cleaned: bool,
}

impl TestDatabase {
    // Shared across integration-test crates; only PostgreSQL API tests need it.
    #[allow(dead_code)]
    pub async fn provision_test_operator(&self) -> String {
        let token = format!("agx_op_v1_{}", "1".repeat(64));
        let verifier = agentrix_coordinator::operator_auth::verifier_for_token(&token)
            .expect("test operator token format");
        self.repository
            .provision_operator_authority(Uuid::new_v4(), verifier)
            .await
            .expect("provision test operator authority");
        token
    }

    pub async fn new() -> Self {
        let database_url = env::var("AGENTRIX_TEST_DATABASE_URL")
            .expect("AGENTRIX_TEST_DATABASE_URL must point to an isolated agentrix_test database");
        let options = PgConnectOptions::from_str(&database_url)
            .expect("AGENTRIX_TEST_DATABASE_URL must be a valid PostgreSQL URL");
        let database = options
            .get_database()
            .expect("test database URL must name a database");
        assert!(
            database == "agentrix_test" || database.starts_with("agentrix_test_"),
            "refusing database test target not explicitly named agentrix_test[_suffix]"
        );

        let admin_pool = PgPoolOptions::new()
            .max_connections(2)
            .connect_with(options.clone())
            .await
            .expect("connect to isolated PostgreSQL test database");
        let schema = format!("agentrix_test_{}", Uuid::new_v4().simple());
        let create_schema = format!("CREATE SCHEMA \"{schema}\"");
        sqlx::query(&create_schema)
            .execute(&admin_pool)
            .await
            .expect("create unique isolated PostgreSQL test schema");

        let search_path = format!("{schema},public");
        let schema_options = options.options([("search_path", search_path.as_str())]);
        let pool = PgPoolOptions::new()
            .max_connections(4)
            .connect_with(schema_options)
            .await
            .expect("connect to isolated PostgreSQL test schema");
        Self {
            admin_pool,
            schema,
            repository: WorkflowRepository::new(pool),
            cleaned: false,
        }
    }

    pub async fn migrated() -> Self {
        let database = Self::new().await;
        database.repository.apply_migrations().await.unwrap();
        database
    }

    pub async fn cleanup(mut self) {
        self.repository.close().await;
        let drop_schema = format!("DROP SCHEMA \"{}\" CASCADE", self.schema);
        sqlx::query(&drop_schema)
            .execute(&self.admin_pool)
            .await
            .expect("drop unique isolated PostgreSQL test schema");
        self.admin_pool.close().await;
        self.cleaned = true;
    }

    pub fn connection_url(&self) -> String {
        let database_url = env::var("AGENTRIX_TEST_DATABASE_URL")
            .expect("AGENTRIX_TEST_DATABASE_URL must remain configured during tests");
        let options = PgConnectOptions::from_str(&database_url)
            .expect("AGENTRIX_TEST_DATABASE_URL must be valid");
        assert!(options.get_database().is_some());
        let separator = if database_url.contains('?') { '&' } else { '?' };
        format!(
            "{database_url}{separator}options=-c%20search_path%3D{}%2Cpublic",
            self.schema,
        )
    }
}

impl Drop for TestDatabase {
    fn drop(&mut self) {
        if self.cleaned {
            return;
        }

        let admin_pool = self.admin_pool.clone();
        let repository = self.repository.clone();
        let schema = self.schema.clone();
        let cleanup = std::thread::Builder::new()
            .name("agentrix-test-schema-cleanup".to_owned())
            .spawn(move || {
                let runtime = tokio::runtime::Builder::new_current_thread()
                    .enable_all()
                    .build()
                    .expect("create schema cleanup runtime");
                runtime.block_on(async move {
                    repository.close().await;
                    let drop_schema = format!("DROP SCHEMA \"{schema}\" CASCADE");
                    let _ = sqlx::query(&drop_schema).execute(&admin_pool).await;
                    admin_pool.close().await;
                });
            });
        if let Ok(cleanup) = cleanup {
            let _ = cleanup.join();
        }
    }
}

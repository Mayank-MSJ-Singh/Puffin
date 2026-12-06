mod auth;
mod investigations;

use std::net::SocketAddr;
use std::path::PathBuf;
use std::time::Duration;

use axum::{
    extract::{DefaultBodyLimit, State},
    http::{header, Request, StatusCode},
    middleware::{self, Next},
    response::Response,
    routing::{get, post},
    Json, Router,
};
use serde_json::{json, Value};
use tower_http::services::ServeDir;
use uuid::Uuid;

#[derive(Clone)]
pub struct AppState {
    pub http: reqwest::Client,
    pub python_api_url: String,
    pub demo_analyst_token: String,
    pub demo_steward_token: String,
}

async fn attach_request_id(mut req: Request<axum::body::Body>, next: Next) -> Response {
    let req_id = Uuid::new_v4().to_string();
    req.headers_mut().insert(
        header::HeaderName::from_static("x-request-id"),
        req_id.parse().expect("valid uuid header"),
    );
    let mut resp = next.run(req).await;
    if let Ok(val) = req_id.parse() {
        resp.headers_mut()
            .insert(header::HeaderName::from_static("x-request-id"), val);
    }
    resp
}

async fn healthz(State(state): State<AppState>) -> (StatusCode, Json<Value>) {
    let url = format!("{}/healthz", state.python_api_url);
    match state.http.get(url).send().await {
        Ok(resp) if resp.status().is_success() => {
            (StatusCode::OK, Json(json!({"status": "ok", "python": "ok"})))
        }
        _ => (
            StatusCode::SERVICE_UNAVAILABLE,
            Json(json!({"status": "degraded", "python": "unavailable"})),
        ),
    }
}

#[tokio::main]
async fn main() {
    let bind_addr = std::env::var("PUFFIN_GATEWAY_BIND").unwrap_or_else(|_| "127.0.0.1:8080".into());
    let python_api_url =
        std::env::var("PUFFIN_PYTHON_API_URL").unwrap_or_else(|_| "http://127.0.0.1:8000".into());
    let web_dir = std::env::var("PUFFIN_WEB_DIR").unwrap_or_else(|_| "../web".into());
    let demo_analyst_token =
        std::env::var("PUFFIN_DEMO_ANALYST_TOKEN").unwrap_or_else(|_| "puffin-demo-analyst".into());
    let demo_steward_token =
        std::env::var("PUFFIN_DEMO_STEWARD_TOKEN").unwrap_or_else(|_| "puffin-demo-steward".into());

    let http = reqwest::Client::builder()
        .timeout(Duration::from_secs(60))
        .build()
        .expect("reqwest client");

    let state = AppState {
        http,
        python_api_url: python_api_url.trim_end_matches('/').to_string(),
        demo_analyst_token,
        demo_steward_token,
    };

    let web_path = PathBuf::from(&web_dir);
    let static_service = ServeDir::new(web_path).append_index_html_on_directories(true);

    let app = Router::new()
        .route("/healthz", get(healthz))
        .route("/auth/login", post(auth::login))
        .route("/v1/publications", get(investigations::list_publications))
        .route("/v1/investigations", post(investigations::create_investigation))
        .route(
            "/v1/investigations/:id",
            get(investigations::get_investigation).delete(investigations::cancel_investigation),
        )
        .route(
            "/v1/investigations/:id/events",
            get(investigations::stream_events),
        )
        .route(
            "/v1/documents/:revision/pages/:page",
            get(investigations::get_document_page),
        )
        .fallback_service(static_service)
        .layer(DefaultBodyLimit::max(64 * 1024))
        .layer(middleware::from_fn(attach_request_id))
        .with_state(state);

    let addr: SocketAddr = bind_addr.parse().expect("valid socket address");
    println!("Puffin Rust gateway listening on http://{addr}");
    let listener = tokio::net::TcpListener::bind(addr)
        .await
        .expect("bind gateway address");
    axum::serve(listener, app)
        .with_graceful_shutdown(async {
            let _ = tokio::signal::ctrl_c().await;
        })
        .await
        .expect("serve gateway");
}

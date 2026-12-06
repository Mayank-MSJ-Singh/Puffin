use axum::{
    body::Body,
    extract::{Path, Query, State},
    http::{header, HeaderMap, StatusCode},
    response::{IntoResponse, Response},
    Json,
};
use futures_util::StreamExt;
use serde::Deserialize;
use serde_json::Value;

use crate::{auth::authenticate_headers, AppState};

#[derive(Deserialize)]
pub struct DocPageQuery {
    pub publication_id: Option<String>,
}

fn forward_status(status: reqwest::StatusCode) -> StatusCode {
    StatusCode::from_u16(status.as_u16()).unwrap_or(StatusCode::BAD_GATEWAY)
}

pub async fn list_publications(
    State(state): State<AppState>,
    headers: HeaderMap,
) -> Result<Response, StatusCode> {
    let user = authenticate_headers(&headers, &state.demo_analyst_token, &state.demo_steward_token)?;
    let url = format!("{}/v1/publications", state.python_api_url);
    let resp = state
        .http
        .get(url)
        .header("X-Puffin-User", user.user_id)
        .send()
        .await
        .map_err(|_| StatusCode::BAD_GATEWAY)?;

    let status = forward_status(resp.status());
    let body: Value = resp.json().await.map_err(|_| StatusCode::BAD_GATEWAY)?;
    Ok((status, Json(body)).into_response())
}

pub async fn create_investigation(
    State(state): State<AppState>,
    headers: HeaderMap,
    Json(payload): Json<Value>,
) -> Result<Response, StatusCode> {
    let user = authenticate_headers(&headers, &state.demo_analyst_token, &state.demo_steward_token)?;
    let url = format!("{}/v1/investigations", state.python_api_url);

    let mut req = state
        .http
        .post(url)
        .header("X-Puffin-User", user.user_id)
        .header("X-Puffin-Role", user.role)
        .json(&payload);

    if let Some(idem) = headers.get("idempotency-key").and_then(|v| v.to_str().ok()) {
        req = req.header("Idempotency-Key", idem);
    }

    let resp = req.send().await.map_err(|_| StatusCode::BAD_GATEWAY)?;
    let status = forward_status(resp.status());
    let body: Value = resp.json().await.map_err(|_| StatusCode::BAD_GATEWAY)?;
    Ok((status, Json(body)).into_response())
}

pub async fn get_investigation(
    State(state): State<AppState>,
    Path(id): Path<String>,
    headers: HeaderMap,
) -> Result<Response, StatusCode> {
    let user = authenticate_headers(&headers, &state.demo_analyst_token, &state.demo_steward_token)?;
    let url = format!("{}/v1/investigations/{}", state.python_api_url, id);
    let resp = state
        .http
        .get(url)
        .header("X-Puffin-User", user.user_id)
        .send()
        .await
        .map_err(|_| StatusCode::BAD_GATEWAY)?;

    let status = forward_status(resp.status());
    let body: Value = resp.json().await.map_err(|_| StatusCode::BAD_GATEWAY)?;
    Ok((status, Json(body)).into_response())
}

pub async fn cancel_investigation(
    State(state): State<AppState>,
    Path(id): Path<String>,
    headers: HeaderMap,
) -> Result<Response, StatusCode> {
    let user = authenticate_headers(&headers, &state.demo_analyst_token, &state.demo_steward_token)?;
    let url = format!("{}/v1/investigations/{}", state.python_api_url, id);
    let resp = state
        .http
        .delete(url)
        .header("X-Puffin-User", user.user_id)
        .send()
        .await
        .map_err(|_| StatusCode::BAD_GATEWAY)?;

    let status = forward_status(resp.status());
    let body: Value = resp.json().await.map_err(|_| StatusCode::BAD_GATEWAY)?;
    Ok((status, Json(body)).into_response())
}

pub async fn stream_events(
    State(state): State<AppState>,
    Path(id): Path<String>,
    headers: HeaderMap,
) -> Result<Response, StatusCode> {
    let user = authenticate_headers(&headers, &state.demo_analyst_token, &state.demo_steward_token)?;
    let url = format!("{}/v1/investigations/{}/events", state.python_api_url, id);

    let mut req = state.http.get(url).header("X-Puffin-User", user.user_id);
    if let Some(last_id) = headers.get("last-event-id").and_then(|v| v.to_str().ok()) {
        req = req.header("Last-Event-ID", last_id);
    }

    let resp = req.send().await.map_err(|_| StatusCode::BAD_GATEWAY)?;
    let status = forward_status(resp.status());
    if !status.is_success() {
        return Err(status);
    }

    let byte_stream = resp.bytes_stream().map(|chunk| {
        chunk.map_err(|err| std::io::Error::new(std::io::ErrorKind::Other, err))
    });

    Response::builder()
        .status(StatusCode::OK)
        .header(header::CONTENT_TYPE, "text/event-stream")
        .header(header::CACHE_CONTROL, "no-cache")
        .body(Body::from_stream(byte_stream))
        .map_err(|_| StatusCode::INTERNAL_SERVER_ERROR)
}

pub async fn get_document_page(
    State(state): State<AppState>,
    Path((revision, page)): Path<(String, u32)>,
    Query(query): Query<DocPageQuery>,
    headers: HeaderMap,
) -> Result<Response, StatusCode> {
    let user = authenticate_headers(&headers, &state.demo_analyst_token, &state.demo_steward_token)?;
    let mut url = format!(
        "{}/v1/documents/{}/pages/{}",
        state.python_api_url, revision, page
    );
    if let Some(pub_id) = query.publication_id {
        url.push_str(&format!("?publication_id={}", pub_id));
    }

    let resp = state
        .http
        .get(url)
        .header("X-Puffin-User", user.user_id)
        .send()
        .await
        .map_err(|_| StatusCode::BAD_GATEWAY)?;

    let status = forward_status(resp.status());
    let body: Value = resp.json().await.map_err(|_| StatusCode::BAD_GATEWAY)?;
    Ok((status, Json(body)).into_response())
}

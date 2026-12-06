use axum::{
    extract::State,
    http::{header, HeaderMap, StatusCode},
    response::{IntoResponse, Response},
    Json,
};
use serde::{Deserialize, Serialize};

use crate::AppState;

/// Authenticated end-user identity forwarded to the private Python API.
#[derive(Clone, Debug)]
pub struct AuthenticatedUser {
    pub user_id: String,
    pub role: String,
}

#[derive(Deserialize)]
pub struct LoginRequest {
    pub token: String,
}

#[derive(Serialize)]
pub struct LoginResponse {
    pub user_id: String,
    pub role: String,
}

/// Resolve a demo analyst/steward token from Authorization Bearer header or cookie.
pub fn authenticate_headers(
    headers: &HeaderMap,
    demo_analyst_token: &str,
    demo_steward_token: &str,
) -> Result<AuthenticatedUser, StatusCode> {
    if let Some(auth_val) = headers.get(header::AUTHORIZATION).and_then(|v| v.to_str().ok()) {
        if let Some(token) = auth_val.strip_prefix("Bearer ") {
            return verify_token(token.trim(), demo_analyst_token, demo_steward_token);
        }
    }

    if let Some(cookie_val) = headers.get(header::COOKIE).and_then(|v| v.to_str().ok()) {
        for part in cookie_val.split(';') {
            let trimmed = part.trim();
            if let Some(token) = trimmed.strip_prefix("puffin_token=") {
                return verify_token(token.trim(), demo_analyst_token, demo_steward_token);
            }
        }
    }

    Err(StatusCode::UNAUTHORIZED)
}

fn verify_token(
    token: &str,
    demo_analyst_token: &str,
    demo_steward_token: &str,
) -> Result<AuthenticatedUser, StatusCode> {
    if token == demo_analyst_token {
        Ok(AuthenticatedUser {
            user_id: "analyst-demo".to_string(),
            role: "analyst".to_string(),
        })
    } else if token == demo_steward_token {
        Ok(AuthenticatedUser {
            user_id: "steward-demo".to_string(),
            role: "steward".to_string(),
        })
    } else {
        Err(StatusCode::UNAUTHORIZED)
    }
}

/// Issue an HttpOnly session cookie for the local browser demo.
pub async fn login(
    State(state): State<AppState>,
    Json(body): Json<LoginRequest>,
) -> Result<Response, StatusCode> {
    let user = verify_token(
        body.token.trim(),
        &state.demo_analyst_token,
        &state.demo_steward_token,
    )?;
    let cookie = format!(
        "puffin_token={}; HttpOnly; SameSite=Lax; Path=/",
        body.token.trim()
    );
    let mut resp = Json(LoginResponse {
        user_id: user.user_id,
        role: user.role,
    })
    .into_response();
    resp.headers_mut().insert(
        header::SET_COOKIE,
        cookie.parse().map_err(|_| StatusCode::INTERNAL_SERVER_ERROR)?,
    );
    Ok(resp)
}

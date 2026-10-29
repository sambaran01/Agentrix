//! Keep browser DNS rebinding outside the coordinator's local-user boundary.

use std::net::IpAddr;

use axum::{
    body::Body,
    http::{Method, Request, Uri, header, uri::Authority},
    middleware::Next,
    response::{IntoResponse, Response},
};

use crate::errors::ApiError;

pub(crate) async fn require_local_authority(request: Request<Body>, next: Next) -> Response {
    let mut hosts = request.headers().get_all(header::HOST).iter();
    let host = hosts.next();
    if hosts.next().is_some()
        || host.is_some_and(|value| !value.to_str().is_ok_and(is_local_authority))
    {
        return ApiError::BadRequest.into_response();
    }
    if request
        .uri()
        .authority()
        .is_some_and(|authority| !is_local_authority(authority.as_str()))
    {
        return ApiError::BadRequest.into_response();
    }
    if matches!(
        *request.method(),
        Method::POST | Method::PUT | Method::PATCH | Method::DELETE
    ) {
        let mut origins = request.headers().get_all(header::ORIGIN).iter();
        let origin = origins.next();
        if origins.next().is_some()
            || origin.is_some_and(|value| !value.to_str().is_ok_and(is_local_origin))
        {
            return ApiError::LocalOriginNotAllowed.into_response();
        }
    }
    // HTTP/1.0 and in-process callers may omit Host. Browser requests always
    // supply an authority. This check does not authenticate trusted local users.
    next.run(request).await
}

fn is_local_origin(value: &str) -> bool {
    // http::Uri discards fragments; an Origin is an authority, never a URL with one.
    if value.contains('#') {
        return false;
    }
    let Ok(origin) = value.parse::<Uri>() else {
        return false;
    };
    matches!(origin.scheme_str(), Some("http" | "https"))
        && origin.path() == "/"
        && origin.query().is_none()
        && origin
            .authority()
            .is_some_and(|authority| is_local_authority(authority.as_str()))
}

fn is_local_authority(value: &str) -> bool {
    if value.contains('@') {
        return false;
    }
    let Ok(authority) = value.parse::<Authority>() else {
        return false;
    };
    let host = authority.host();
    let Some(suffix) = value.strip_prefix(host) else {
        return false;
    };
    if !suffix.is_empty()
        && !suffix
            .strip_prefix(':')
            .is_some_and(|port| port.parse::<u16>().is_ok())
    {
        return false;
    }
    host.eq_ignore_ascii_case("localhost")
        || host
            .trim_start_matches('[')
            .trim_end_matches(']')
            .parse::<IpAddr>()
            .is_ok_and(|address| address.is_loopback())
}

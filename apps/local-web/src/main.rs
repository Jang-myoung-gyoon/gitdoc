use std::{env, error::Error, future::Future, io, net::Ipv4Addr, process::ExitCode};

use axum::{
    body::Body,
    extract::{Request, State},
    http::{header, HeaderMap, HeaderName, HeaderValue, Method, StatusCode},
    response::{IntoResponse, Response},
    Router,
};
use hyper::client::conn::http1;
use hyper_util::rt::TokioIo;
use tokio::{net::TcpStream, sync::oneshot};

mod routing;
use routing::ReadRoute;

// The read engine accepts the original request and returns the local web contract's
// status, headers, and body. Keeping the body streaming preserves download semantics.
trait ReadEngine {
    fn read(&self, route: ReadRoute, request: Request) -> impl Future<Output = Response> + Send;
}

#[derive(Clone)]
struct LegacyEngine {
    backend: LegacyBackend,
    trace: bool,
}

#[derive(Clone)]
struct LegacyBackend {
    port: u16,
    key: HeaderValue,
}

impl ReadEngine for LegacyEngine {
    async fn read(&self, route: ReadRoute, request: Request) -> Response {
        let response = self.backend.forward(request).await;
        if self.trace {
            eprintln!(
                "gitdoc-local-web legacy-engine {route:?} {}",
                response.status().as_u16()
            );
        }
        response
    }
}

fn remove_hop_headers(headers: &mut HeaderMap) {
    let nominated: Vec<_> = headers
        .get_all(header::CONNECTION)
        .iter()
        .filter_map(|value| value.to_str().ok())
        .flat_map(|value| value.split(','))
        .filter_map(|name| HeaderName::from_bytes(name.trim().as_bytes()).ok())
        .collect();
    for name in nominated {
        // The legacy app needs both fields for trusted-host and same-origin checks.
        if name != header::HOST && name != header::ORIGIN {
            headers.remove(name);
        }
    }
    for name in [
        "connection",
        "keep-alive",
        "proxy-connection",
        "te",
        "trailer",
        "transfer-encoding",
        "upgrade",
    ] {
        headers.remove(name);
    }
}

impl LegacyBackend {
    async fn proxy(&self, mut request: Request) -> Result<Response, Box<dyn Error + Send + Sync>> {
        let path = request
            .uri()
            .path_and_query()
            .map_or("/", |value| value.as_str());
        *request.uri_mut() = path.parse()?;
        remove_hop_headers(request.headers_mut());
        request
            .headers_mut()
            .insert("x-gitdoc-local-backend", self.key.clone());
        let socket = TcpStream::connect((Ipv4Addr::LOCALHOST, self.port)).await?;
        let (mut sender, connection) = http1::handshake(TokioIo::new(socket)).await?;
        tokio::spawn(connection);
        let mut response = sender.send_request(request).await?.map(Body::new);
        remove_hop_headers(response.headers_mut());
        Ok(response)
    }

    async fn forward(&self, request: Request) -> Response {
        match self.proxy(request).await {
            Ok(response) => response,
            Err(error) => {
                eprintln!("gitdoc-local-web backend request failed: {error}");
                (StatusCode::BAD_GATEWAY, "GitDoc local backend unavailable").into_response()
            }
        }
    }
}

#[derive(Clone)]
struct App<Engine> {
    prefix: String,
    reader: Engine,
    legacy: LegacyBackend,
    trace: bool,
}

async fn dispatch<Engine: ReadEngine>(
    State(app): State<App<Engine>>,
    request: Request,
) -> Response {
    let route = match *request.method() {
        Method::GET | Method::HEAD => ReadRoute::matching(&app.prefix, request.uri().path()),
        _ => None,
    };
    match route {
        Some(route) => {
            if app.trace {
                eprintln!("gitdoc-local-web read-boundary {route:?}");
            }
            app.reader.read(route, request).await
        }
        None => app.legacy.forward(request).await,
    }
}

async fn serve() -> Result<(), Box<dyn Error>> {
    let args: Vec<_> = env::args().skip(1).collect();
    let [port, backend_port, prefix] = args.as_slice() else {
        return Err("expected public port, legacy backend port and workspace prefix".into());
    };
    let port: u16 = port.parse()?;
    let mut key = String::new();
    io::stdin().read_line(&mut key)?;
    let key = key.trim_end();
    if key.len() != 64 || !key.bytes().all(|byte| byte.is_ascii_hexdigit()) {
        return Err("invalid local backend key".into());
    }
    let mut key = HeaderValue::from_str(key)?;
    key.set_sensitive(true);
    let legacy = LegacyBackend {
        port: backend_port.parse()?,
        key,
    };
    let trace = env::var_os("DOCVERS_AXUM_TRACE").is_some();
    let app = App {
        prefix: prefix.clone(),
        reader: LegacyEngine {
            backend: legacy.clone(),
            trace,
        },
        legacy,
        trace,
    };
    let listener = tokio::net::TcpListener::bind((Ipv4Addr::LOCALHOST, port)).await?;
    let (stop, stopped) = oneshot::channel();
    std::thread::spawn(move || {
        let _ = io::copy(&mut io::stdin().lock(), &mut io::sink());
        let _ = stop.send(());
    });
    eprintln!("Running on http://127.0.0.1:{port}");
    axum::serve(
        listener,
        Router::new()
            .fallback(dispatch::<LegacyEngine>)
            .with_state(app),
    )
    .with_graceful_shutdown(async {
        let _ = stopped.await;
    })
    .await?;
    Ok(())
}

#[tokio::main]
async fn main() -> ExitCode {
    match serve().await {
        Ok(()) => ExitCode::SUCCESS,
        Err(error) => {
            eprintln!("gitdoc-local-web: {error}");
            ExitCode::FAILURE
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::sync::atomic::{AtomicUsize, Ordering};

    struct DownloadReader<'a>(&'a AtomicUsize);

    impl ReadEngine for DownloadReader<'_> {
        async fn read(&self, route: ReadRoute, request: Request) -> Response {
            assert!(matches!(route, ReadRoute::Download));
            assert_eq!(request.method(), Method::GET);
            assert_eq!(
                request.uri(),
                "/workspace/synthetic/documents/1/versions/2/file?download=1"
            );
            assert_eq!(request.headers()[header::RANGE], "bytes=0-5");
            self.0.fetch_add(1, Ordering::Relaxed);
            (
                StatusCode::PARTIAL_CONTENT,
                [(header::CONTENT_RANGE, "bytes 0-5/12")],
                "sample",
            )
                .into_response()
        }
    }

    #[tokio::test]
    async fn version_download_passes_the_request_and_response_through_the_read_port() {
        let calls = AtomicUsize::new(0);
        let app = App {
            prefix: "/workspace/synthetic".into(),
            reader: DownloadReader(&calls),
            legacy: LegacyBackend {
                port: 0,
                key: HeaderValue::from_static("synthetic"),
            },
            trace: false,
        };
        let request = Request::builder()
            .uri("/workspace/synthetic/documents/1/versions/2/file?download=1")
            .header(header::RANGE, "bytes=0-5")
            .body(Body::empty())
            .unwrap();
        let response = dispatch(State(app), request).await;
        assert_eq!(calls.load(Ordering::Relaxed), 1);
        assert_eq!(response.status(), StatusCode::PARTIAL_CONTENT);
        assert_eq!(response.headers()[header::CONTENT_RANGE], "bytes 0-5/12");
        assert_eq!(
            axum::body::to_bytes(response.into_body(), 6).await.unwrap(),
            "sample"
        );
    }
}

# TEMPLATE based on the original nginx.conf (TCP "stream" proxy).
# deploy.sh fills the upstream block below with one server line per Ready worker.
events {
    worker_connections 1024;
}

stream {
    # Include the client TCP source port and subsecond timestamp so each
    # connection can be matched to passive client-side traffic captures.
    # Stream mode cannot inspect the HTTP request-ID header; emit a stable
    # server-side connection identifier alongside the client's source port.
    log_format upstreamlog 'conn=$connection $remote_addr:$remote_port [$msec] routed to: $upstream_addr';
    access_log /var/log/nginx/access.log upstreamlog;

    upstream jfn_gateways {
@@SERVERS@@
    }

    server {
        listen 8000;
        proxy_pass jfn_gateways;
        proxy_timeout 30s;
        proxy_connect_timeout 5s;
    }
}

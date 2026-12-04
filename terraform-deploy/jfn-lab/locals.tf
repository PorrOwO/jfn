locals {
  gateway = cidrhost(var.network_cidr, 1)
  prefix  = split("/", var.network_cidr)[1]

  manager = {
    name = "jfn-manager"
    ip   = cidrhost(var.network_cidr, 10)
    mac  = "52:54:00:6a:00:0a"
  }

  # worker i -> .(20+i), member i -> .(30+i). Members are fixed per backend.
  workers = {
    for i in range(var.worker_count) : tostring(i) => {
      name = "jfn-worker-${i}"
      ip   = cidrhost(var.network_cidr, 20 + i)
      mac  = format("52:54:00:6a:01:%02x", i)
    }
  }
  member_count = var.backend == "couchdb" ? var.couchdb_count : var.etcd_count
  members = {
    for i in range(local.member_count) : tostring(i) => {
      name = "jfn-member-${i}"
      ip   = cidrhost(var.network_cidr, 30 + i)
      mac  = format("52:54:00:6a:02:%02x", i)
    }
  }

  # every VM except the manager, in one map so one set of resources builds them all
  nodes = merge(
    { for k, w in local.workers : "worker-${k}" => merge(w, { role = "worker", memory = var.worker_memory_mb, vcpu = var.worker_vcpus }) },
    { for k, m in local.members : "member-${k}" => merge(m, { role = "member", memory = var.backend == "couchdb" ? var.couchdb_memory_mb : var.etcd_memory_mb, vcpu = var.backend == "couchdb" ? var.couchdb_vcpus : var.etcd_vcpus }) },
  )

  ssh_keys = [for p in var.ssh_public_key_paths : trimspace(file(pathexpand(p)))]

  couchdb_endpoints    = [for k, n in local.members : "${n.ip}:5984"]
  etcd_endpoints       = [for k, n in local.members : "${n.ip}:2379"]
  etcd_initial_cluster = join(",", [for k, n in local.members : "${n.name}=http://${n.ip}:2380"])

  # Stack that runs the fixed CouchDB tier: one service per member, pinned by hostname,
  # client/peer URLs use the VM IPs (known in advance), ports published in host mode.
  couchdb_stack_yaml = yamlencode({
    services = {
      for k, n in local.members : "couchdb-${k}" => {
        image = var.couchdb_image
        environment = [
          "COUCHDB_USER=${var.couchdb_user}",
          "COUCHDB_PASSWORD=${var.couchdb_password}",
          "COUCHDB_SECRET=${var.couchdb_secret}",
          "COUCHDB_ERLANG_COOKIE=${var.couchdb_erlang_cookie}",
          "NODENAME=${n.ip}",
          "ERL_FLAGS=-setcookie ${var.couchdb_erlang_cookie} -kernel inet_dist_listen_min 9100 -kernel inet_dist_listen_max 9100",
        ]
        ports = [
          { target = 5984, published = 5984, protocol = "tcp", mode = "host" },
          { target = 4369, published = 4369, protocol = "tcp", mode = "host" },
          { target = 9100, published = 9100, protocol = "tcp", mode = "host" },
        ]
        volumes = ["couchdb-data-${k}:/opt/couchdb/data"]
        deploy = {
          replicas  = 1
          placement = { constraints = ["node.hostname == ${n.name}"] }
        }
      }
    }
    volumes = { for k, n in local.members : "couchdb-data-${k}" => {} }
  })

  etcd_stack_yaml = yamlencode({
    services = {
      for k, n in local.members : "etcd-${k}" => {
        image = var.etcd_image
        command = [
          "/usr/local/bin/etcd",
          "--name=${n.name}",
          "--data-dir=/etcd-data",
          "--listen-client-urls=http://0.0.0.0:2379",
          "--advertise-client-urls=http://${n.ip}:2379",
          "--listen-peer-urls=http://0.0.0.0:2380",
          "--initial-advertise-peer-urls=http://${n.ip}:2380",
          "--initial-cluster=${local.etcd_initial_cluster}",
          "--initial-cluster-token=jfn-etcd",
          "--initial-cluster-state=new",
          "--heartbeat-interval=${var.etcd_heartbeat_ms}",
          "--election-timeout=${var.etcd_election_ms}",
        ]
        ports = [
          { target = 2379, published = 2379, protocol = "tcp", mode = "host" },
          { target = 2380, published = 2380, protocol = "tcp", mode = "host" },
        ]
        volumes = ["etcd-data-${k}:/etcd-data"]
        deploy = {
          replicas  = 1
          placement = { constraints = ["node.hostname == ${n.name}"] }
        }
      }
    }
    volumes = { for k, n in local.members : "etcd-data-${k}" => {} }
  })

  cluster_env = <<-EOT
    BACKEND="${var.backend}"
    STORE_ENDPOINTS="${join(" ", var.backend == "couchdb" ? local.couchdb_endpoints : local.etcd_endpoints)}"
    COUCHDB_USER="${var.couchdb_user}"
    COUCHDB_PASSWORD="${var.couchdb_password}"
    WORKER_COUNT=${var.worker_count}
    MEMBER_COUNT=${local.member_count}
  EOT
}

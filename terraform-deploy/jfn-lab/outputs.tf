output "manager_ip" {
  value = local.manager.ip
}

output "worker_ips" {
  value = { for k, w in local.workers : w.name => w.ip }
}

output "backend" {
  value = var.backend
}

output "member_ips" {
  value = { for k, m in local.members : m.name => m.ip }
}

output "store_endpoints" {
  value = var.backend == "couchdb" ? local.couchdb_endpoints : local.etcd_endpoints
}

output "ssh_manager" {
  value = "ssh -i ${var.ssh_private_key_path} debian@${local.manager.ip}"
}

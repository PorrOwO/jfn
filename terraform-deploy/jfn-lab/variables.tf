variable "libvirt_uri" {
  type    = string
  default = "qemu:///system"
}

variable "storage_pool" {
  type    = string
  default = "default"
}

variable "golden_image_path" {
  description = "Frozen golden image (never booted directly; every VM is a copy-on-write clone of it)"
  type        = string
  default     = "/var/lib/libvirt/images/jfn-golden-deployment-v2.qcow2"
}

variable "base_volume_name" {
  description = "Name of the base volume copied into the pool. Bump the suffix when you rebuild the golden image."
  type        = string
  default     = "jfn-base-deployment-v2.qcow2"
}

variable "backend" {
  description = "Function catalog backend for this fresh lab"
  type        = string
  default     = "couchdb"
  validation {
    condition     = contains(["couchdb", "etcd"], var.backend)
    error_message = "backend must be couchdb or etcd."
  }
}

# ---- cluster shape --------------------------------------------------------
variable "worker_count" {
  description = "Number of JFN nodes (each is an isolated JFN instance)"
  type        = number
  default     = 3
  validation {
    condition     = var.worker_count >= 0 && var.worker_count <= 9
    error_message = "worker_count must be between 0 and 9 (IPs .20-.29)."
  }
}

variable "couchdb_count" {
  description = "Size of the fixed CouchDB tier. Keep it odd; change it only on a fresh cluster."
  type        = number
  default     = 3
  validation {
    condition     = contains([1, 3, 5], var.couchdb_count)
    error_message = "couchdb_count must be 1, 3 or 5."
  }
}

variable "etcd_count" {
  type    = number
  default = 3
  validation {
    condition     = contains([1, 3, 5], var.etcd_count)
    error_message = "etcd_count must be 1, 3 or 5."
  }
}

variable "network_cidr" {
  description = "Dedicated lab network (must not overlap your other libvirt networks)"
  type        = string
  default     = "192.168.130.0/24"
}

# ---- sizes -----------------------------------------------------------------
variable "manager_vcpus" {
  type    = number
  default = 1
}
variable "manager_memory_mb" {
  type    = number
  default = 1024
}
variable "worker_vcpus" {
  type    = number
  default = 2
}
variable "worker_memory_mb" {
  type    = number
  default = 2048
}
variable "couchdb_vcpus" {
  type    = number
  default = 1
}
variable "couchdb_memory_mb" {
  type    = number
  default = 1024
}
variable "etcd_vcpus" {
  type    = number
  default = 1
}
variable "etcd_memory_mb" {
  type    = number
  default = 1024
}

variable "disk_size_bytes" {
  description = "Virtual disk size per VM (must be >= the golden image size)"
  type        = number
  default     = 21474836480 # 20 GiB
}

# ---- couchdb ---------------------------------------------------------------
variable "couchdb_image" {
  description = "Pinned CouchDB image reference (digest must be present in the golden image)"
  type        = string
  default     = "couchdb@sha256:0ba6b4b8dd823232185fa2c7de04634b925be62f97c9b7cbece7dd9119470e17"
}

variable "couchdb_user" {
  description = "CouchDB admin username"
  type        = string
  default     = "admin"
}

variable "couchdb_password" {
  description = "CouchDB admin password"
  type        = string
  default     = "password"
}

variable "couchdb_secret" {
  description = "Shared cookie / secret for CouchDB token auth"
  type        = string
  default     = "jfn-secret-key"
}

variable "couchdb_erlang_cookie" {
  description = "Erlang distributed cluster cookie"
  type        = string
  default     = "jfn-cookie"
}

variable "etcd_image" {
  type    = string
  default = "quay.io/coreos/etcd:v3.5.9"
}

variable "etcd_heartbeat_ms" {
  type    = number
  default = 300
}

variable "etcd_election_ms" {
  type    = number
  default = 3000
}

# ---- access ----------------------------------------------------------------
variable "ssh_private_key_path" {
  type    = string
  default = "~/.ssh/jfn_lab"
}

variable "ssh_public_key_paths" {
  type    = list(string)
  default = ["~/.ssh/jfn_lab.pub"]
}

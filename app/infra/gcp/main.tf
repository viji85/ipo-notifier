terraform {
  required_providers {
    google = { source = "hashicorp/google" }
  }
}

provider "google" {
  project = var.project_id
  region  = var.region
}

resource "google_container_cluster" "gke" {
  name     = var.cluster_name
  location = var.region

  remove_default_node_pool = true
  initial_node_count       = 1
}

resource "google_container_node_pool" "primary" {
  name     = "primary-node-pool"
  cluster  = google_container_cluster.gke.name
  location = var.region
  node_count = 1   # reduce nodes for dev

  node_config {
    machine_type = "e2-medium"
    disk_size_gb = 100      # lower boot disk (default can be large)
    oauth_scopes = ["https://www.googleapis.com/auth/cloud-platform"]
  }
}

resource "google_artifact_registry_repository" "repo" {
  provider = google
  location = var.region
  repository_id = "ipo-notifier"
  format = "DOCKER"
}

resource "google_storage_bucket" "backups" {
  name     = "ipo-notifier-backups-${var.project_id}"
  location = var.region
  force_destroy = true
}


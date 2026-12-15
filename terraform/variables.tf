variable "region" {
  type    = string
  default = "ap-south-1"
}

variable "name" {
  type    = string
  default = "kubesentinel"
}

variable "instance_type" {
  description = "Needs at least 4 GiB of RAM for the full stack."
  type        = string
  default     = "c7i-flex.large"
}

variable "allowed_cidrs" {
  description = "Who may open the dashboard, e.g. [\"203.0.113.7/32\"]. The site is plain HTTP, so keep this narrow."
  type        = list(string)
  validation {
    condition     = !contains(var.allowed_cidrs, "0.0.0.0/0")
    error_message = "Do not expose the plain-HTTP dashboard to the whole internet."
  }
}

variable "github_repository" {
  description = "owner/repo"
  type        = string
}

variable "github_owner_id" {
  type    = string
  default = ""
}

variable "github_repo_id" {
  type    = string
  default = ""
}

variable "create_github_oidc_provider" {
  description = "Set false if your AWS account already has the GitHub OIDC provider."
  type        = bool
  default     = true
}

variable "k3s_version" {
  type    = string
  default = "v1.36.7+k3s1"
}

variable "helm_version" {
  type    = string
  default = "v4.3.3"
}

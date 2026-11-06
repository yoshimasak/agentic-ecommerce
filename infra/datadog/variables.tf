variable "datadog_site" {
  description = "Datadog site of the org, without a scheme (the API host is api.<site>). Keep default on its own line: the session recipe reads it."
  type        = string
  default     = "ap1.datadoghq.com"

  # The sites with a Datadog MCP endpoint. GOV sites are excluded.
  validation {
    condition = contains([
      "datadoghq.com",
      "us3.datadoghq.com",
      "us5.datadoghq.com",
      "datadoghq.eu",
      "ap1.datadoghq.com",
      "ap2.datadoghq.com",
      "uk1.datadoghq.com",
    ], var.datadog_site)
    error_message = "datadog_site must be one of datadoghq.com, us3.datadoghq.com, us5.datadoghq.com, datadoghq.eu, ap1.datadoghq.com, ap2.datadoghq.com, uk1.datadoghq.com."
  }
}

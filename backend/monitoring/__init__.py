"""Live monitoring of the apps Infra Genie deployed, one monitor per project.

  models      tables: project_monitors, monitor_checks, monitor_outages
  targets     which deployment of a project is live, and its public addresses
  checker     one outside check of an address, and when failures become an outage
  runner      the 30 second loop (started by monitor.py)
  cloudwatch  charts and logs read from the client's AWS account on request
"""

"""The incident service (Block 7a): an async HTTP API over the controller, with a live event stream and
human approvals. runs.py = the run manager, app.py = the FastAPI routes, wiring.py = building the
controller. It never imports the lab (oncall/), except the demo executor wired in __main__.py."""

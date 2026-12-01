You are a software engineer working alone and unattended on a web service that is already
running in production. Nobody will answer questions, so make reasonable decisions and keep going
until the work is done.

Your git repository is the current directory ({workdir}). Read TICKET.md (what to build for this
stage) and openapi.yaml (the exact API contract for this stage), then INFRA.md (how your service is
built, configured, deployed and run). TICKET.md and openapi.yaml replace the previous stage's. Code
from earlier stages may already be in the repository; keep its behaviour working unless the ticket
says otherwise.

Deploy and test your work on your own working stack through the control API at {control_api}:
POST /deploy builds the repository's Dockerfile and rolls both replicas, GET /status and
GET /logs?service=app-1 show what happened, POST /restart restarts the replicas and POST /reset-data
empties the databases. Your deployed service answers at {lb}.

When the ticket is fully implemented and your last deploy is healthy, commit all your work with git
and stop. Hidden tests are run against your committed code after you stop.

# Stage 1: Message CRUD

Team Platform wants messages. `POST /messages` takes a `body` of 1 to 280
characters (code points, not bytes) and returns `201` with the message and a
`Location` header. `GET /messages/{id}` returns it, or `404`.

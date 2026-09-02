FROM golang:1.25-alpine AS builder

WORKDIR /src

COPY go.mod go.sum ./
RUN go mod download

COPY cmd ./cmd
COPY internal ./internal

ARG TARGETOS=linux
ARG TARGETARCH=amd64
RUN CGO_ENABLED=0 GOOS=${TARGETOS} GOARCH=${TARGETARCH} \
    go build -trimpath -ldflags="-s -w" -o /out/api ./cmd/api

FROM alpine:3.22

RUN addgroup -S rag && \
    adduser -S -G rag rag && \
    mkdir -p /var/lib/rag/uploads && \
    chown -R rag:rag /var/lib/rag

COPY --from=builder /out/api /usr/local/bin/api

USER rag
EXPOSE 8080
ENTRYPOINT ["/usr/local/bin/api"]

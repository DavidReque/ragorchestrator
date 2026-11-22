package observability

import (
	"fmt"
	"net/http"
	"slices"
	"strconv"
	"strings"
	"sync"
	"time"
)

const prometheusContentType = "text/plain; version=0.0.4; charset=utf-8"

var defaultHTTPDurationBuckets = []float64{
	0.005, 0.01, 0.025, 0.05, 0.1, 0.25, 0.5, 1, 2.5, 5, 10, 30,
}

var labelEscaper = strings.NewReplacer(
	`\`, `\\`,
	`"`, `\"`,
	"\n", `\n`,
)

type httpRequestKey struct {
	method string
	route  string
	status int
}

type httpDurationKey struct {
	method string
	route  string
}

type outboxEventKey struct {
	eventType string
	outcome   string
}

type histogramSeries struct {
	buckets []uint64
	count   uint64
	sum     float64
}

// Metrics stores operational counters and histograms in Prometheus 0.0.4 text format.
type Metrics struct {
	mu               sync.Mutex
	httpRequests     map[httpRequestKey]uint64
	httpDurations    map[httpDurationKey]*histogramSeries
	outboxEvents     map[outboxEventKey]uint64
	staleTasksFailed int64
}

// NewMetrics creates an initialized Metrics registry.
func NewMetrics() *Metrics {
	return &Metrics{
		httpRequests:  make(map[httpRequestKey]uint64),
		httpDurations: make(map[httpDurationKey]*histogramSeries),
		outboxEvents:  make(map[outboxEventKey]uint64),
	}
}

// ObserveHTTPRequest records a completed HTTP request count and duration.
func (m *Metrics) ObserveHTTPRequest(method, route string, status int, duration time.Duration) {
	if m == nil {
		return
	}
	seconds := duration.Seconds()
	if seconds < 0 {
		seconds = 0
	}

	m.mu.Lock()
	defer m.mu.Unlock()

	m.httpRequests[httpRequestKey{method: method, route: route, status: status}]++

	durKey := httpDurationKey{method: method, route: route}
	series, ok := m.httpDurations[durKey]
	if !ok {
		series = &histogramSeries{
			buckets: make([]uint64, len(defaultHTTPDurationBuckets)),
		}
		m.httpDurations[durKey] = series
	}
	series.count++
	series.sum += seconds
	for i, bound := range defaultHTTPDurationBuckets {
		if seconds <= bound {
			series.buckets[i]++
		}
	}
}

// IncOutboxEvent increments the outbox event counter for an event type and outcome.
func (m *Metrics) IncOutboxEvent(eventType, outcome string) {
	if m == nil {
		return
	}
	m.mu.Lock()
	defer m.mu.Unlock()
	m.outboxEvents[outboxEventKey{eventType: eventType, outcome: outcome}]++
}

// AddStaleTasksFailed adds count to the total number of stale processing tasks failed.
func (m *Metrics) AddStaleTasksFailed(count int64) {
	if m == nil || count <= 0 {
		return
	}
	m.mu.Lock()
	defer m.mu.Unlock()
	m.staleTasksFailed += count
}

// Render formats all recorded metrics in Prometheus 0.0.4 text exposition format.
func (m *Metrics) Render() string {
	m.mu.Lock()
	defer m.mu.Unlock()

	var b strings.Builder

	b.WriteString("# HELP rag_api_http_requests_total Total number of HTTP requests handled by the API.\n")
	b.WriteString("# TYPE rag_api_http_requests_total counter\n")
	reqKeys := make([]httpRequestKey, 0, len(m.httpRequests))
	for k := range m.httpRequests {
		reqKeys = append(reqKeys, k)
	}
	slices.SortFunc(reqKeys, func(a, c httpRequestKey) int {
		if a.method != c.method {
			return strings.Compare(a.method, c.method)
		}
		if a.route != c.route {
			return strings.Compare(a.route, c.route)
		}
		return a.status - c.status
	})
	for _, k := range reqKeys {
		fmt.Fprintf(&b, `rag_api_http_requests_total{method="%s",route="%s",status="%s"} %d`+"\n",
			escapeLabelValue(k.method), escapeLabelValue(k.route), strconv.Itoa(k.status), m.httpRequests[k])
	}

	b.WriteString("# HELP rag_api_http_request_duration_seconds HTTP request latency in seconds.\n")
	b.WriteString("# TYPE rag_api_http_request_duration_seconds histogram\n")
	durKeys := make([]httpDurationKey, 0, len(m.httpDurations))
	for k := range m.httpDurations {
		durKeys = append(durKeys, k)
	}
	slices.SortFunc(durKeys, func(a, c httpDurationKey) int {
		if a.method != c.method {
			return strings.Compare(a.method, c.method)
		}
		return strings.Compare(a.route, c.route)
	})
	for _, k := range durKeys {
		series := m.httpDurations[k]
		method := escapeLabelValue(k.method)
		route := escapeLabelValue(k.route)
		for i, bound := range defaultHTTPDurationBuckets {
			fmt.Fprintf(&b, `rag_api_http_request_duration_seconds_bucket{method="%s",route="%s",le="%s"} %d`+"\n",
				method, route, strconv.FormatFloat(bound, 'g', -1, 64), series.buckets[i])
		}
		fmt.Fprintf(&b, `rag_api_http_request_duration_seconds_bucket{method="%s",route="%s",le="+Inf"} %d`+"\n",
			method, route, series.count)
		fmt.Fprintf(&b, `rag_api_http_request_duration_seconds_sum{method="%s",route="%s"} %s`+"\n",
			method, route, strconv.FormatFloat(series.sum, 'g', -1, 64))
		fmt.Fprintf(&b, `rag_api_http_request_duration_seconds_count{method="%s",route="%s"} %d`+"\n",
			method, route, series.count)
	}

	b.WriteString("# HELP rag_api_outbox_events_total Total number of outbox events processed by outcome.\n")
	b.WriteString("# TYPE rag_api_outbox_events_total counter\n")
	outboxKeys := make([]outboxEventKey, 0, len(m.outboxEvents))
	for k := range m.outboxEvents {
		outboxKeys = append(outboxKeys, k)
	}
	slices.SortFunc(outboxKeys, func(a, c outboxEventKey) int {
		if a.eventType != c.eventType {
			return strings.Compare(a.eventType, c.eventType)
		}
		return strings.Compare(a.outcome, c.outcome)
	})
	for _, k := range outboxKeys {
		fmt.Fprintf(&b, `rag_api_outbox_events_total{event_type="%s",outcome="%s"} %d`+"\n",
			escapeLabelValue(k.eventType), escapeLabelValue(k.outcome), m.outboxEvents[k])
	}

	b.WriteString("# HELP rag_api_stale_tasks_failed_total Total number of stale processing tasks marked failed.\n")
	b.WriteString("# TYPE rag_api_stale_tasks_failed_total counter\n")
	fmt.Fprintf(&b, "rag_api_stale_tasks_failed_total %d\n", m.staleTasksFailed)

	return b.String()
}

// Handler returns an http.Handler that serves metrics in Prometheus text format.
func (m *Metrics) Handler() http.Handler {
	return http.HandlerFunc(func(w http.ResponseWriter, _ *http.Request) {
		w.Header().Set("Content-Type", prometheusContentType)
		w.WriteHeader(http.StatusOK)
		_, _ = w.Write([]byte(m.Render()))
	})
}

func escapeLabelValue(value string) string {
	return labelEscaper.Replace(value)
}

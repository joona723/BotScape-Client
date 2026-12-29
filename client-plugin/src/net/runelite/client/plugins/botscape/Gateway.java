package net.runelite.client.plugins.botscape;

import java.net.URI;
import java.net.URLEncoder;
import java.net.http.HttpClient;
import java.net.http.HttpRequest;
import java.net.http.HttpResponse;
import java.nio.charset.StandardCharsets;
import java.time.Duration;
import java.util.List;
import java.util.Map;

/** Talks to the server's bot gateway (http://127.0.0.1:7780). */
final class Gateway {
    private static final String BASE = System.getProperty("botscape.gateway", "http://127.0.0.1:7780");
    private static final HttpClient HTTP = HttpClient.newBuilder().connectTimeout(Duration.ofSeconds(2)).build();

    private static final HttpClient SECURE = HttpClient.newBuilder().connectTimeout(Duration.ofSeconds(5)).build();
    private static final String PUBLIC_GATEWAY = "http://botscape.zazuosu.com:7780";
    /** -Dbotscape.securegate: tests only. */
    private static final String SECURE_GATE = System.getProperty("botscape.securegate", "https://zazuosu.com/osrs/gw");

    private static java.nio.file.Path root = java.nio.file.Path.of(".");
    private static String main = "simba";
    private static volatile String token;

    private Gateway() {}

    /** The gateway's address, for the scripts this client starts (their BOT_GATEWAY). */
    static String base() {
        return BASE;
    }

    /** The client config server on the same host (live map, activity): port 8080. */
    static String configBase() {
        URI uri = URI.create(BASE);
        return uri.getScheme() + "://" + uri.getHost() + ":8080";
    }

    /** This client's sign-in, signed in first if needed (null on the host, which uses its admin key). */
    static String token() {
        authorize(HttpRequest.newBuilder(URI.create(BASE + "/players")));
        return token;
    }

    /** Where bots/<main>/bot.env and (on the host) the server's admin key are. */
    static void configure(java.nio.file.Path root, String main) {
        Gateway.root = root;
        Gateway.main = main;
        token = null;
    }

    /** The host uses the server's admin key; a player signs in with their own character. */
    private static HttpRequest.Builder authorize(HttpRequest.Builder builder) {
        java.nio.file.Path adminKey = root.resolve("rsmod").resolve(".data").resolve("gateway-admin.key");
        try {
            if (java.nio.file.Files.exists(adminKey)) {
                return builder.header("X-Admin-Key", java.nio.file.Files.readString(adminKey).strip());
            }
            if (token == null) {
                String password = null;
                for (String line : java.nio.file.Files.readAllLines(root.resolve("bots").resolve(main).resolve("bot.env"))) {
                    if (line.startsWith("PASSWORD=")) {
                        password = line.substring(9).strip();
                    }
                }
                if (password != null) {
                    HttpRequest req = HttpRequest.newBuilder(URI.create(BASE + "/auth"))
                            .timeout(Duration.ofSeconds(10))
                            .header("Content-Type", "application/json")
                            .POST(HttpRequest.BodyPublishers.ofString(Json.write(Map.of("name", main, "password", password))))
                            .build();
                    String t = str(map(Json.parse(sendSecret(req).body())).get("token"));
                    token = t.isEmpty() ? null : t;
                }
            }
        } catch (Exception ignored) {
            // Offline or no credentials: the call goes out unsigned and fails with 401.
        }
        return token == null ? builder : builder.header("Authorization", "Bearer " + token);
    }

    /** This install is signed in: the host's admin key, or a token from bots/<main>/bot.env. */
    static boolean signedIn() {
        if (java.nio.file.Files.exists(root.resolve("rsmod").resolve(".data").resolve("gateway-admin.key"))) {
            return true;
        }
        return token() != null;
    }

    static Object get(String path) throws Exception {
        HttpRequest req = authorize(HttpRequest.newBuilder(URI.create(BASE + path)).timeout(Duration.ofSeconds(5))).GET().build();
        return Json.parse(HTTP.send(req, HttpResponse.BodyHandlers.ofString()).body());
    }

    /** GET from another local service, e.g. the map server's /api/activity on port 8080. */
    static Object getUrl(String url) throws Exception {
        HttpRequest req = HttpRequest.newBuilder(URI.create(url)).timeout(Duration.ofSeconds(3)).GET().build();
        return Json.parse(HTTP.send(req, HttpResponse.BodyHandlers.ofString()).body());
    }

    /** The server's game cache version (public GET /version), or null when the server doesn't answer. */
    static String cacheVersion() {
        try {
            String v = str(map(getUrl(BASE + "/version")).get("cache"));
            return v.isEmpty() ? null : v;
        } catch (Exception e) {
            return null;
        }
    }

    /** True when the url answers 200 (any body). */
    static boolean answers(String url) {
        try {
            HttpRequest req = HttpRequest.newBuilder(URI.create(url)).timeout(Duration.ofSeconds(5)).GET().build();
            return HTTP.send(req, HttpResponse.BodyHandlers.discarding()).statusCode() == 200;
        } catch (Exception e) {
            return false;
        }
    }

    /** A signed-in POST to the map server on the same host (/api/running, /api/stop): it asks for the gateway's sign-in. */
    static Object postUrl(String url, Map<String, ?> body) throws Exception {
        HttpRequest req = authorize(HttpRequest.newBuilder(URI.create(url))).timeout(Duration.ofSeconds(3))
                .header("Content-Type", "application/json")
                .POST(HttpRequest.BodyPublishers.ofString(Json.write(body))).build();
        HttpResponse<String> answer = HTTP.send(req, HttpResponse.BodyHandlers.ofString());
        if (answer.statusCode() == 401) {
            token = null;   // the server restarted and forgot our sign-in: the next call signs in again
        }
        return Json.parse(answer.body());
    }

    /**
     * Sends a request with a password in it: to the public server over HTTPS, through zazuosu.com/osrs/gw (security scan
     * 2026-12-29: it went readable to port 7780). Without X-BS-Gateway in the answer the website couldn't pass it on (down,
     * or an older one): the gateway is asked itself, so a website problem never locks anyone out.
     */
    private static HttpResponse<String> sendSecret(HttpRequest req) throws Exception {
        String url = req.uri().toString();
        if (url.startsWith(PUBLIC_GATEWAY + "/")) {
            String path = url.substring(PUBLIC_GATEWAY.length());
            HttpRequest.Builder b = HttpRequest.newBuilder(URI.create(SECURE_GATE + path)).timeout(Duration.ofSeconds(15))
                    .POST(req.bodyPublisher().orElseThrow());
            req.headers().map().forEach((k, vs) -> {
                if (!k.equalsIgnoreCase("X-Admin-Key")) {
                    vs.forEach(v -> b.header(k, v));
                }
            });
            try {
                HttpResponse<String> answer = SECURE.send(b.build(), HttpResponse.BodyHandlers.ofString());
                if (answer.headers().firstValue("X-BS-Gateway").isPresent()) {
                    return answer;
                }
            } catch (java.net.http.HttpConnectTimeoutException | java.net.ConnectException | javax.net.ssl.SSLException e) {
                // Never connected: the gateway itself, below.
            } catch (java.io.IOException e) {
                if (!path.startsWith("/auth")) {
                    throw e;   // sent, no answer: a start may have happened
                }
            }
        }
        return HTTP.send(req, HttpResponse.BodyHandlers.ofString());
    }

    static Object post(String path, Map<String, ?> body) throws Exception {
        HttpRequest req = authorize(HttpRequest.newBuilder(URI.create(BASE + path)))
                .timeout(Duration.ofSeconds(15))
                .header("Content-Type", "application/json")
                .POST(HttpRequest.BodyPublishers.ofString(body == null ? "" : Json.write(body)))
                .build();
        HttpResponse<String> answer = body != null && body.containsKey("password") ? sendSecret(req)
                : HTTP.send(req, HttpResponse.BodyHandlers.ofString());
        return Json.parse(answer.body());
    }

    static String enc(String name) {
        return URLEncoder.encode(name, StandardCharsets.UTF_8).replace("+", "%20");
    }

    @SuppressWarnings("unchecked")
    static Map<String, Object> map(Object o) {
        return o instanceof Map ? (Map<String, Object>) o : Map.of();
    }

    @SuppressWarnings("unchecked")
    static List<Object> list(Object o) {
        return o instanceof List ? (List<Object>) o : List.of();
    }

    static int num(Object o) {
        return o instanceof Number n ? n.intValue() : 0;
    }

    static String str(Object o) {
        return o == null ? "" : o.toString();
    }
}

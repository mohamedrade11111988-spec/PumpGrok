const http = require("http");
const fs = require("fs");
const path = require("path");

const PORT = process.env.PORT || 3000;
const SECRET = process.env.WEBHOOK_SECRET || "";
const alerts = [];
const MAX_ALERTS = 100;

const server = http.createServer((req, res) => {
  const url = new URL(req.url, `http://${req.headers.host || "localhost"}`);

  if (req.method === "GET" && (url.pathname === "/" || url.pathname === "/index.html")) {
    const html = fs.readFileSync(path.join(__dirname, "public", "index.html"));
    res.writeHead(200, { "Content-Type": "text/html; charset=utf-8" });
    return res.end(html);
  }

  if (req.method === "GET" && url.pathname === "/health") {
    res.writeHead(200, { "Content-Type": "application/json" });
    return res.end(JSON.stringify({ ok: true, service: "Chartavia Webhook" }));
  }

  if (req.method === "GET" && url.pathname === "/api/alerts") {
    res.writeHead(200, { "Content-Type": "application/json", "Cache-Control": "no-store" });
    return res.end(JSON.stringify(alerts));
  }

  if (req.method === "POST" && url.pathname === "/webhook") {
    if (SECRET && url.searchParams.get("key") !== SECRET) {
      res.writeHead(401, { "Content-Type": "application/json" });
      return res.end(JSON.stringify({ ok: false, error: "Unauthorized" }));
    }

    let body = "";
    req.on("data", chunk => {
      body += chunk;
      if (body.length > 100_000) req.destroy();
    });
    req.on("end", () => {
      let payload;
      try { payload = JSON.parse(body || "{}"); }
      catch { payload = body; }

      alerts.unshift({
        id: Date.now().toString(36) + Math.random().toString(36).slice(2, 7),
        receivedAt: new Date().toISOString(),
        headers: {
          "content-type": req.headers["content-type"] || "",
          "user-agent": req.headers["user-agent"] || ""
        },
        payload
      });
      if (alerts.length > MAX_ALERTS) alerts.length = MAX_ALERTS;

      res.writeHead(200, { "Content-Type": "application/json" });
      res.end(JSON.stringify({ ok: true, received: true }));
    });
    return;
  }

  res.writeHead(404, { "Content-Type": "application/json" });
  res.end(JSON.stringify({ error: "Not found" }));
});

server.listen(PORT, "0.0.0.0", () => {
  console.log(`Chartavia webhook listening on ${PORT}`);
});

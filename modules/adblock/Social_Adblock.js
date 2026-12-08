/**
 * Google Search AdBlock Script for Shadowrocket
 * Targets Google Search sponsored ads in HTML responses.
 * YouTube ad cleanup is handled by the dedicated YouTube scripts in this module.
 */
(function () {
  if (typeof $response === "undefined" || !$response || !$response.body) {
    $done({});
    return;
  }

  const url = ($request && $request.url) ? $request.url : "";
  const body = $response.body;

  try {
    if (url.includes("google.") && url.includes("/search?") && typeof body === "string") {
      if (body.includes("id=\"tads\"") || body.includes("id=\"bottomads\"") || body.includes("data-text-ad")) {
        const styleInject = "<style>#tads,#bottomads,#tvcap,.uEierd,.commercial-unit-desktop-top,.commercial-unit-mobile-top,[data-text-ad]{display:none!important;height:0!important;visibility:hidden!important;}</style></head>";
        $done({ body: body.replace("</head>", styleInject) });
        return;
      }
    }
    $done({});
  } catch (e) {
    $done({});
  }
})();

/**
 * Google Search HTML sponsored-result cleanup.
 * Google domain routing and network-level ad blocking are maintained in uu.conf.
 */
(function () {
  if (typeof $response === "undefined" || !$response || typeof $response.body !== "string") {
    $done({});
    return;
  }
  let body = $response.body;
  try {
    if (
      body.includes('id="tads"') ||
      body.includes('id="bottomads"') ||
      body.includes('data-text-ad')
    ) {
      const styleInject = '<style>#tads,#bottomads,#tvcap,.uEierd,.commercial-unit-desktop-top,.commercial-unit-mobile-top,[data-text-ad]{display:none!important;height:0!important;visibility:hidden!important;}</style>';
      if (body.includes("</head>")) {
        body = body.replace("</head>", styleInject + "</head>");
        $done({ body });
        return;
      }
    }
    $done({});
  } catch (e) {
    $done({});
  }
})();

const assert = require("node:assert/strict");
const { chromium } = require("playwright");

async function smoke() {
  const target = new URL(process.env.TANKKOLL_SMOKE_URL || "http://127.0.0.1:8792/");
  const executablePath = process.env.TANKKOLL_CHROMIUM || undefined;
  const browser = await chromium.launch({ executablePath });
  try {
    for (const width of [1440, 768, 390]) {
      const httpCredentials = process.env.TANKKOLL_SMOKE_TOKEN ? {
        username: "tankkoll", password: process.env.TANKKOLL_SMOKE_TOKEN, origin: target.origin,
      } : undefined;
      const page = await browser.newPage({ viewport: { width, height: 900 }, httpCredentials });
      const errors = [];
      page.on("pageerror", error => errors.push(error.message));
      // Exercise the data views even when external tiles and scripts are unavailable.
      await page.route("**/*", route => {
        const request = route.request();
        return new URL(request.url()).origin === target.origin && request.method() === "GET"
          ? route.continue()
          : route.abort();
      });
      const ready = page.waitForResponse(response => response.url().includes("/api/stations?"));
      const root = await page.goto(target.href);
      assert.equal(root.status(), 200);
      assert.equal((await ready).status(), 200);
      await page.locator("#stationRows tr").first().waitFor({ state: "visible" });
      if (width === 390) assert.equal(await page.locator("#localMapCard").isVisible(), false);
      await page.locator("[data-ov-tab=sweden]").click();
      await page.locator("#seCoverageMeta").filter({ hasText: "OSM stations" }).waitFor();
      assert.deepEqual(errors, []);
      console.log(`${width}px: local station list and Sweden catalog rendered without external assets`);
      await page.close();
    }
  } finally {
    await browser.close();
  }
}

smoke().catch(error => {
  console.error(error.message);
  process.exitCode = 1;
});

"""Regression tests for lazy-loading Skills & Agency catalogs, caching, and batched DOM."""

import json
import re
import shutil
import subprocess
import unittest

try:
    from research.tests._desktop_sources import (
        get_combined_ui_js_path,
        read_desktop_ui_js,
    )
except ImportError:
    try:
        from tests._desktop_sources import (
            get_combined_ui_js_path,
            read_desktop_ui_js,
        )
    except ImportError:
        from _desktop_sources import (
            get_combined_ui_js_path,
            read_desktop_ui_js,
        )
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent.parent
APP_JS_PATH = get_combined_ui_js_path()


def _extract_js_block(source: str, pattern: str, label: str) -> str:
    match = re.search(pattern, source, re.DOTALL)
    if match is None:
        raise AssertionError(f"Could not locate {label} in desktop/ui/app.js")
    return match.group(1)


class TestSkillsLazyLoadingAndCaching(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app_js = read_desktop_ui_js()

    def test_startup_and_setup_chat_do_not_eagerly_fetch_skills_or_agency_catalogs(
        self,
    ):
        dom_body = _extract_js_block(
            self.app_js,
            r'document\.addEventListener\("DOMContentLoaded",\s*async\s*\(\)\s*=>\s*\{(.*?)\n\}\);',
            "DOMContentLoaded",
        )
        self.assertNotIn("loadSkills(", dom_body)
        self.assertNotIn("loadAgencyCatalog(", dom_body)
        self.assertEqual(
            dom_body.count("syncDynamicMcpPromptsToSlashCommands()"),
            1,
            "DOMContentLoaded should invoke syncDynamicMcpPromptsToSlashCommands() once",
        )

        setup_chat_body = _extract_js_block(
            self.app_js,
            r"function setupChat\(\)\s*\{(.*?)\n\}",
            "setupChat",
        )
        self.assertNotIn("loadAgencyCatalog(", setup_chat_body)

        setup_skills_body = _extract_js_block(
            self.app_js,
            r"function setupSkills\(\)\s*\{(.*?)\n\}",
            "setupSkills",
        )
        self.assertNotIn("syncDynamicMcpPromptsToSlashCommands(", setup_skills_body)

    def test_load_skills_implements_cache_key_and_inflight_dedup(self):
        self.assertIn("let skillsInFlight = null;", self.app_js)
        load_skills_body = _extract_js_block(
            self.app_js,
            r"async function loadSkills\(forceRefresh = false\)\s*\{(.*?)\n\}",
            "loadSkills(forceRefresh = false)",
        )
        self.assertIn("skillsInFlight", load_skills_body)
        self.assertIn("_getSkillsCacheKey()", load_skills_body)
        self.assertIn("_skillsCacheDirty", load_skills_body)
        self.assertIn("_skillsCacheData", load_skills_body)
        self.assertNotIn("loadAgencyCatalog(", load_skills_body)

        cache_key_body = _extract_js_block(
            self.app_js,
            r"function _getSkillsCacheKey\(\)\s*\{(.*?)\n\}",
            "_getSkillsCacheKey",
        )
        self.assertIn("activeProjectPath", cache_key_body)
        self.assertIn("_scanExternalWorkspaceSkills", cache_key_body)

    def test_invalidate_skills_cache_and_switch_tab_wiring(self):
        invalidate_body = _extract_js_block(
            self.app_js,
            r"function invalidateSkillsCache\([^)]*\)\s*\{(.*?)\n\}",
            "invalidateSkillsCache",
        )
        self.assertIn("_skillsCacheDirty = true;", invalidate_body)
        self.assertIn("isSkillsViewActive()", invalidate_body)
        self.assertIn("loadSkills(true)", invalidate_body)

        switch_tab_body = _extract_js_block(
            self.app_js,
            r"function switchTab\(tab\)\s*\{(.*?)\n\}",
            "switchTab",
        )
        self.assertIn("_lifecycleHooks.loadSkills?.(false)", switch_tab_body)
        self.assertIn("_lifecycleHooks.loadAgencyCatalog(false)", switch_tab_body)
        self.assertIn(
            "_lifecycleHooks.renderAgencyDivisionOptions?.()", switch_tab_body
        )
        self.assertIn("_lifecycleHooks.renderAgencyDirectory?.()", switch_tab_body)

        # Mutation and toggle handlers should invalidate instead of calling uncached loadSkills()
        invalidate_calls = self.app_js.count(
            "invalidateSkillsCache("
        ) + self.app_js.count("invalidateSkillsCache?.(")
        self.assertGreaterEqual(
            invalidate_calls,
            12,  # definition + 11 call sites
            "All skill/workspace mutation handlers must call invalidateSkillsCache()",
        )

    def test_agency_catalog_defers_hidden_dom_rendering(self):
        catalog_body = _extract_js_block(
            self.app_js,
            r"async function loadAgencyCatalog\(forceRefresh = false\)\s*\{(.*?)\n\}",
            "loadAgencyCatalog(forceRefresh = false)",
        )
        self.assertIn("isSkillsViewActive", catalog_body)
        self.assertIn("_agencyDirectoryRendered", catalog_body)

    def test_catalog_grids_use_document_fragment_batching(self):
        ecc_body = _extract_js_block(
            self.app_js,
            r'function renderEccSkillsLibrary\(query = ""\)\s*\{(.*?)\n\}',
            "renderEccSkillsLibrary",
        )
        self.assertIn("document.createDocumentFragment()", ecc_body)
        self.assertIn("grid.appendChild(frag)", ecc_body)

        agency_body = _extract_js_block(
            self.app_js,
            r"function renderAgencyDirectory\(\)\s*\{(.*?)\n\}",
            "renderAgencyDirectory",
        )
        self.assertIn("document.createDocumentFragment()", agency_body)
        self.assertIn("grid.appendChild(frag)", agency_body)

        skills_body = _extract_js_block(
            self.app_js,
            r"function renderSkillsList\(skills\)\s*\{(.*?)\n\}",
            "renderSkillsList",
        )
        self.assertIn("document.createDocumentFragment()", skills_body)
        self.assertIn("skillsCatalogGrid.appendChild(frag)", skills_body)

    def test_runtime_skills_cache_dedup_and_invalidation_in_node(self):
        node_bin = shutil.which("node")
        if not node_bin:
            self.skipTest("node is not available in PATH")

        # Extract the caching & invalidation slice from app.js and verify behavior in Node
        start_idx = self.app_js.index("let _skillsCacheData = null;")
        end_idx = self.app_js.index("function renderAgencyDivisionOptions()")
        skills_slice = self.app_js[start_idx:end_idx]

        agency_start = self.app_js.index("let agencyCatalog = [];")
        agency_end = self.app_js.index("function getFilteredAgencyAgents(")
        agency_slice = self.app_js[agency_start:agency_end]

        harness = (
            """
const assert = require("assert");
let API_BASE = "http://127.0.0.1:8765";
let activeProjectPath = "/proj/a";
let _scanExternalWorkspaceSkills = false;
let currentTab = "chat";
let eccSkillsCatalog = [];
let skillsViewActive = false;

const document = {
  getElementById(id) {
    if (id === "view-skills") {
      return { classList: { contains: (c) => c === "active" && skillsViewActive } };
    }
    return null;
  },
};

let fetchCalls = [];
let renderSkillsCount = 0;
let renderEccCount = 0;
let renderAgencyDivCount = 0;
let renderAgencyDirCount = 0;
let promptSyncCount = 0;
let pendingResolvers = [];

function renderSkillsList() { renderSkillsCount += 1; }
function renderEccSkillsLibrary() { renderEccCount += 1; }
function renderAgencyDivisionOptions() { renderAgencyDivCount += 1; }
function renderAgencyDirectory() { renderAgencyDirCount += 1; }
function syncDynamicMcpPromptsToSlashCommands() { promptSyncCount += 1; }

async function fetch(url) {
  fetchCalls.push(url);
  if (url.includes("/api/skills")) {
    return new Promise((resolve) => {
      pendingResolvers.push(() =>
        resolve({
          json: async () => ({
            success: true,
            skills: [{ id: "internet", enabled: true }],
            ecc_skills: [{ id: "ecc1", name: "ECC 1" }],
          }),
        })
      );
    });
  }
  if (url.includes("/api/agents/catalog")) {
    return {
      json: async () => ({
        success: true,
        agents: [{ id: "agent1", name: "Agent 1" }],
        divisions: [{ division: "engineering", count: 1 }],
      }),
    };
  }
  throw new Error("Unexpected URL: " + url);
}
"""
            + agency_slice
            + "\n"
            + skills_slice
            + """
(async () => {
  // 1. @mention loadAgencyCatalog while view-skills is hidden -> skips DOM rendering
  skillsViewActive = false;
  currentTab = "chat";
  await loadAgencyCatalog(false);
  assert.strictEqual(fetchCalls.filter((u) => u.includes("/api/agents/catalog")).length, 1);
  assert.strictEqual(renderAgencyDivCount, 0, "hidden agency division options must not render");
  assert.strictEqual(renderAgencyDirCount, 0, "hidden agency directory must not render");
  assert.strictEqual(_agencyDirectoryRendered, false);

  // 2. Concurrent loadSkills(false) calls deduplicate via skillsInFlight
  skillsViewActive = true;
  currentTab = "skills";
  const p1 = loadSkills(false);
  const p2 = loadSkills(false);
  assert.strictEqual(fetchCalls.filter((u) => u.includes("/api/skills")).length, 1);
  while (pendingResolvers.length) pendingResolvers.shift()();
  await Promise.all([p1, p2]);
  assert.strictEqual(renderSkillsCount, 1);
  assert.strictEqual(renderEccCount, 1);

  // 3. Repeat loadSkills(false) with unchanged project & scan hits cache (0 fetches, 0 re-renders)
  await loadSkills(false);
  assert.strictEqual(fetchCalls.filter((u) => u.includes("/api/skills")).length, 1);
  assert.strictEqual(renderSkillsCount, 1);

  // 4. Changing project key invalidates cache lookup on next loadSkills(false)
  activeProjectPath = "/proj/b";
  const p3 = loadSkills(false);
  while (pendingResolvers.length) pendingResolvers.shift()();
  await p3;
  assert.strictEqual(fetchCalls.filter((u) => u.includes("/api/skills")).length, 2);
  assert.strictEqual(renderSkillsCount, 2);

  // 5. invalidateSkillsCache() while hidden marks dirty without fetching immediately
  skillsViewActive = false;
  currentTab = "chat";
  invalidateSkillsCache();
  assert.strictEqual(fetchCalls.filter((u) => u.includes("/api/skills")).length, 2);

  // Next Skills tab entry fetches fresh data
  skillsViewActive = true;
  currentTab = "skills";
  const p4 = loadSkills(false);
  while (pendingResolvers.length) pendingResolvers.shift()();
  await p4;
  assert.strictEqual(fetchCalls.filter((u) => u.includes("/api/skills")).length, 3);

  // 6. invalidateSkillsCache() while active fetches immediately
  const p5 = invalidateSkillsCache();
  while (pendingResolvers.length) pendingResolvers.shift()();
  await p5;
  assert.strictEqual(fetchCalls.filter((u) => u.includes("/api/skills")).length, 4);

  console.log(JSON.stringify({ ok: true, fetches: fetchCalls.length }));
})().catch((err) => {
  console.error(err);
  process.exit(1);
});
"""
        )

        proc = subprocess.run(
            [node_bin, "-e", harness],
            capture_output=True,
            text=True,
            timeout=15,
            check=False,
        )
        self.assertEqual(
            proc.returncode,
            0,
            f"Node runtime verification failed:\nSTDOUT:\n{proc.stdout}\nSTDERR:\n{proc.stderr}",
        )
        payload = json.loads(proc.stdout.strip().splitlines()[-1])
        self.assertTrue(payload["ok"])


if __name__ == "__main__":
    unittest.main()

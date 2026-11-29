"use strict";

const assert = require("node:assert/strict");
const {createHash} = require("node:crypto");
const {readFileSync} = require("node:fs");
const path = require("node:path");
const test = require("node:test");
const {finalizationOperations, finalize, propose, pinProposalBase} =
  require("../deploy/release_please_ops.cjs");

const dependencyRoot = process.env.RUNNER_TEMP
  ? path.join(process.env.RUNNER_TEMP, "release-please")
  : path.join(__dirname, "../deploy/release-please");
const install = path.join(dependencyRoot, "node_modules", "release-please");
const {GitHub, Manifest, VERSION, setLogger} = require(install);
const {DefaultChangelogNotes} = require(path.join(install, "build/src/changelog-notes/default"));
assert.equal(VERSION, "17.6.0");
const silent = () => {};
setLogger({debug: silent, info: silent, warn: silent, error: silent, trace: silent});

const expected = {sha: "a".repeat(40), version: "0.1.0", tag: "v0.1.0", pr: "7"};
const otherSha = "b".repeat(40);
const branch = "release-please--branches--main--components--plotroom";
const pending = "autorelease: pending";
const tagged = "autorelease: tagged";
const oldNotes = "## 0.0.9 (2026-11-27)\n\n* Earlier entry";
const reviewedNotes = "## 0.1.0 (2026-11-28)\n\n\n### Features\n\n* build the local MCP board";
const changelog = `# Changelog\n\n${reviewedNotes}\n\n${oldNotes}\n`;
const truncatedBody = ":robot: I have created a release\n\n## Summary by Kody\n* Bump the package version.";
const reviewedTitle = "chore(main): release plotroom 0.1.0";
const repository = "/repos/mgd43b/plotroom";
const config = JSON.parse(readFileSync(path.join(__dirname, "../release-please-config.json")));

function pull(labels, overrides) {
  return {
    number: 7, merged_at: "2026-11-28T20:00:00Z", merge_commit_sha: expected.sha,
    title: reviewedTitle, body: truncatedBody,
    head: {ref: branch}, base: {ref: "main"},
    labels: [...labels].map((name) => ({name})),
    ...overrides,
  };
}

async function fixture(options = {}) {
  const labels = new Set(options.labels ?? [pending, "maintainer-reviewed"]);
  const requests = [];
  const effects = [];
  let removeError = options.removeError;
  const state = {
    state: options.start ?? "missing", releaseId: 9, attempt: 1,
    body: options.existingBody ?? reviewedNotes,
  };
  const files = {
    "release-please-config.json": JSON.stringify(options.config ?? config),
    ".release-please-manifest.json": JSON.stringify({".": expected.version}),
  };
  const writes = {
    create(params) {
      effects.push("create");
      assert.deepEqual(params, {
        name: expected.tag, tag_name: expected.tag, body: options.notes ?? reviewedNotes,
        draft: false, prerelease: false, target_commitish: expected.sha,
      });
      state.state = options.afterCreate ?? "released";
      state.body = params.body;
      if (options.createError) throw new Error("fixture private writer error");
      return {
        tag_name: expected.tag, draft: false, id: options.ackId ?? state.releaseId,
        target_commitish: options.ackSha ?? expected.sha,
      };
    },
    add(params) {
      effects.push("add tagged");
      assert.deepEqual(params, {labels: [tagged]});
      if (options.addError) throw new Error("fixture private label error");
      if (!options.skipAdd) labels.add(tagged);
      if (options.changeReceiptOnAdd) state.releaseId++;
      if (options.changeBodyOnAdd) state.body = "Edited release notes";
      return [];
    },
    remove() {
      effects.push("remove pending");
      if (removeError) {
        removeError = false;
        throw new Error("fixture private label error");
      }
      if (!options.skipRemove) labels.delete(pending);
      if (options.changeAttemptOnRemove) state.attempt++;
      return [];
    },
  };
  const fetch = async (url, request) => {
    const {hostname, pathname, searchParams} = new URL(url);
    assert.equal(hostname, "api.github.com");
    assert.ok(pathname.startsWith(repository));
    const endpoint = pathname.slice(repository.length);
    requests.push([request.method, endpoint]);
    const response = (data) => Response.json(data);
    if (request.method === "GET") {
      if (endpoint === `/git/trees/${expected.sha}`) {
        return response({tree: Object.keys(files).map((name, index) =>
          ({path: name, type: "blob", sha: String(index)})), truncated: false});
      }
      if (endpoint === "/git/blobs/0" || endpoint === "/git/blobs/1") {
        return response({content: Buffer.from(Object.values(files)[Number(endpoint.at(-1))]).toString("base64")});
      }
      if (endpoint === "/pulls") {
        assert.equal(searchParams.get("base"), "main");
        assert.equal(searchParams.get("state"), "closed");
        return response([pull(labels, options.pull), ...(options.extraPulls ?? [])]);
      }
    }
    if (request.method === "POST" && endpoint === "/releases") {
      return response(writes.create(JSON.parse(request.body)));
    }
    if (request.method === "POST" && endpoint === "/issues/7/labels") {
      return response(writes.add(JSON.parse(request.body)));
    }
    if (request.method === "DELETE" && endpoint === "/issues/7/labels/autorelease%3A%20pending") {
      return response(writes.remove());
    }
    assert.fail(`unexpected fake GitHub request: ${request.method} ${endpoint}`);
  };
  const github = await GitHub.create({
    owner: "mgd43b", repo: "plotroom", defaultBranch: "main", token: "fixture", fetch,
  });
  const read = (sha) => {
    assert.equal(sha, expected.sha);
    return options.changelog ?? changelog;
  };
  const gate = () => {
    effects.push("gate");
    if (state.state === "ambiguous") throw new Error("ambiguous release receipt");
    return {
      attempt: state.attempt, state: state.state, pending: labels.has(pending),
      tagged: labels.has(tagged), release_id: state.state === "released" ? state.releaseId : null,
      release_body_sha256: state.state === "released" ?
        createHash("sha256").update(state.body, "utf8").digest("hex") : null,
    };
  };
  return {github, labels, requests, effects, run: () =>
    finalize(expected, gate, finalizationOperations(github, Manifest, expected, read))};
}

test("the locked planner loses the historical truncated body and recovers immutable notes", async () => {
  // Unpatched behavior of the actual library with the same sanitized PR body.
  const historical = await fixture();
  const original = await Manifest.fromManifest(historical.github, expected.sha);
  original.targetBranch = "main";
  assert.deepEqual(await original.buildReleases(), []);
  const proof = await fixture();
  const result = await proof.run();
  assert.deepEqual(result, {
    release_created: "true", release_verified: "true", sha: expected.sha, tag_name: expected.tag,
    version: expected.version, ci_attempt: "1",
  });
  assert.deepEqual(proof.effects, [
    "gate", "gate", "create", "gate", "add tagged", "gate", "remove pending", "gate",
  ]);
  assert.deepEqual([...proof.labels], ["maintainer-reviewed", tagged]);
  assert.ok(proof.requests.some(([, endpoint]) => endpoint === `/git/trees/${expected.sha}`));
  assert.deepEqual(proof.requests.filter(([method]) => method !== "GET"), [
    ["POST", "/releases"], ["POST", "/issues/7/labels"],
    ["DELETE", "/issues/7/labels/autorelease%3A%20pending"],
  ]);
});

test("pinned generator's compare heading and notes survive edited body text verbatim", async () => {
  const migration = [
    "## Migration", "", "## 2.0 migration", "", "## 2.0.0 migration", "",
    "~~~text", "## 0.1.0 (2026-11-28)", "~~~",
  ].join("\n");
  const notes = await new DefaultChangelogNotes().buildNotes([{
    sha: expected.sha, type: "feat", references: [], bareMessage: "Fixture",
    message: "feat!: Fixture",
    notes: [{title: "BREAKING CHANGE", text: `Migration is required.\n\n${migration}`}],
  }], {
    owner: "mgd43b", repository: "plotroom", version: expected.version,
    previousTag: "v0.0.9", currentTag: expected.tag,
  });
  assert.match(notes, /^## \[0\.1\.0\]\(https:\/\/github\.com\/mgd43b\/plotroom\/compare\/v0\.0\.9\.\.\.v0\.1\.0\) /);
  assert.ok(notes.includes(migration));
  const proof = await fixture({
    pull: {body: "---\n\n## [8.9.0]\n\nBogus notes\n\n---"},
    changelog: `# Changelog\n\n${notes}\n\n${oldNotes}\n`, notes,
  });
  assert.equal((await proof.run()).release_verified, "true");
});

for (const [label, options, error] of [
  ["wrong SHA", {pull: {merge_commit_sha: otherSha}}, /did not find the reviewed/],
  ["different PR", {pull: {number: 8}}, /another merged PR/],
  ["wrong base", {pull: {base: {ref: "other"}}}, /did not find the reviewed/],
  ["wrong branch", {pull: {head: {ref: "ordinary"}}}, /did not find the reviewed/],
  ["wrong version", {pull: {title: "chore(main): release plotroom 0.2.0"}}, /exactly the reviewed root release/],
  ["no merged PR", {pull: {merged_at: null}}, /exactly the reviewed root release/],
  ["competing pending merge", {extraPulls: [pull([pending], {number: 8})]}, /another merged PR/],
  ["no pending label", {labels: []}, /exactly the reviewed root release/],
  ["extra package candidate", {
    config: {...config, packages: {...config.packages, other: config.packages["."]}},
  }, /exactly the reviewed root release/],
  ["draft setup", {config: {...config, draft: true}}, /exactly the reviewed root release/],
  ["prerelease setup", {config: {...config, prerelease: true}}, /exactly the reviewed root release/],
  ["force tag setup", {config: {...config, "force-tag-creation": true}}, /exactly the reviewed root release/],
  ["wrong changelog version", {changelog: oldNotes}, /does not start/],
  ["duplicate changelog heading", {changelog: `${reviewedNotes}\n\n${reviewedNotes}`}, /ambiguous/],
  ["undated later release heading", {changelog: `${reviewedNotes}\n\n## 0.0.9`}, /invalid/],
  ["malformed later release link", {changelog: `${reviewedNotes}\n\n## [0.0.9](broken)`}, /invalid/],
  ["unclosed changelog fence", {changelog: `${reviewedNotes}\n\n\x60\x60\x60text\n${oldNotes}`}, /unclosed code fence/],
  ["empty changelog notes", {changelog: "## 0.1.0 (2026-11-28)\n"}, /has no notes/],
  ["foreign comparison heading", {changelog: "## [0.1.0](https://example.invalid) (2026-11-28)\n* Notes"}, /invalid/],
  ["impossible changelog date", {changelog: "## 0.1.0 (2026-02-30)\n* Notes"}, /invalid/],
]) {
  test(`refuses ${label} before a write`, async () => {
    const proof = await fixture(options);
    await assert.rejects(proof.run(), error);
    assert.ok(proof.requests.every(([method]) => method === "GET"));
  });
}

test("after an ambiguous writer error, the exact remote receipt permits bookkeeping once", async () => {
  const proof = await fixture({createError: true});
  const result = await proof.run();
  assert.equal(result.release_created, "false");
  assert.equal(result.release_verified, "true");
  assert.equal(proof.effects.filter((item) => item === "create").length, 1);
  assert.deepEqual([...proof.labels], ["maintainer-reviewed", tagged]);
});

for (const [label, options, error] of [
  ["missing receipt", {afterCreate: "missing", createError: true}, /did not verify/],
  ["tag without a release", {afterCreate: "tag-only", createError: true}, /did not verify/],
  ["ambiguous receipt", {afterCreate: "ambiguous", createError: true}, /ambiguous release receipt/],
  ["wrong acknowledgement ID", {ackId: 10}, /receipt changed/],
  ["wrong accepted commit", {ackSha: otherSha}, /writer response does not match/],
  ["tagged write failure", {addError: true}, /could not add/],
  ["ineffective tagged write", {skipAdd: true}, /missing the tagged label/],
  ["changed receipt during labeling", {changeReceiptOnAdd: true}, /receipt changed/],
  ["same-ID body edit during labeling", {changeBodyOnAdd: true}, /body differs/],
  ["pending removal failure", {removeError: true}, /could not remove/],
  ["ineffective pending removal", {skipRemove: true}, /labels are inconsistent/],
  ["changed CI after labeling", {changeAttemptOnRemove: true}, /CI attempt changed/],
]) {
  test(`withholds promotion for ${label}`, async () => {
    const proof = await fixture(options);
    await assert.rejects(proof.run(), error);
    assert.equal(proof.effects.filter((item) => item === "create").length, 1);
    assert.ok(proof.labels.has("maintainer-reviewed"));
    if (!options.removeError && !options.skipRemove && !options.changeAttemptOnRemove) {
      assert.ok(!proof.effects.includes("remove pending"));
    }
  });
}

test("an already verified release with exact notes completes label repair without planning or creation", async () => {
  const proof = await fixture({start: "released", labels: [pending, tagged, "maintainer-reviewed"]});
  assert.equal((await proof.run()).release_created, "false");
  assert.deepEqual(proof.effects, ["gate", "gate", "remove pending", "gate"]);
  assert.deepEqual([...proof.labels], [tagged, "maintainer-reviewed"]);
});

test("an existing release repairs a PR with neither release label without recreating it", async () => {
  const proof = await fixture({start: "released", labels: ["maintainer-reviewed"]});
  const result = await proof.run();
  assert.equal(result.release_created, "false");
  assert.equal(result.release_verified, "true");
  assert.deepEqual(proof.effects, ["gate", "gate", "add tagged", "gate"]);
  assert.deepEqual([...proof.labels], ["maintainer-reviewed", tagged]);
});

test("an existing release with unrelated notes stops before planning or any write", async () => {
  const proof = await fixture({start: "released", existingBody: "Unrelated notes"});
  await assert.rejects(proof.run(), /body differs/);
  assert.deepEqual(proof.effects, ["gate"]);
  assert.deepEqual(proof.requests, []);
});

test("a partial label failure resumes from the existing receipt without recreation", async () => {
  const proof = await fixture({removeError: true});
  await assert.rejects(proof.run(), /could not remove/);
  assert.deepEqual([...proof.labels], [pending, "maintainer-reviewed", tagged]);
  assert.equal((await proof.run()).release_created, "false");
  assert.equal(proof.effects.filter((item) => item === "create").length, 1);
  assert.equal(proof.effects.filter((item) => item === "add tagged").length, 1);
  assert.deepEqual([...proof.labels], ["maintainer-reviewed", tagged]);
});

test("tag-only recovery accepts the verified tag despite a target_commitish echo", async () => {
  const proof = await fixture({start: "tag-only", ackSha: "main"});
  assert.equal((await proof.run()).release_created, "true");
});

for (const changed of [{state: "missing", attempt: 2}, {state: "released", attempt: 1}]) {
  test(`refuses changed pre-write approval ${JSON.stringify(changed)}`, async () => {
    const initial = {state: "missing", attempt: 1, pending: true};
    const gates = [initial, {...initial, ...changed}];
    await assert.rejects(finalize(expected, () => gates.shift(), {
      loadNotes: () => reviewedNotes,
      plan: async () => ({}),
      create: () => assert.fail("write called"),
    }), /changed/);
  });
}

test("proposal reads reviewed files and refuses a moving writer base", async () => {
  const reads = [];
  let head = expected.sha;
  const github = {
    async getFileContentsOnBranch(file, ref) { reads.push([file, ref]); },
    async graphqlRequest(args) {
      assert.match(args.query, /oid\s+history/);
      return {repository:{ref:{target:{oid:head}}}};
    },
    octokit: {
      repos: {getBranch: async () => ({data: {commit: {sha: head}}})},
      git: {getRef: async () => ({data: {object: {sha: head}}})},
    },
  };
  pinProposalBase(github, expected.sha);
  await github.getFileContentsOnBranch("pyproject.toml", "main");
  assert.deepEqual(reads, [["pyproject.toml", expected.sha]]);
  const query = {owner:"mgd43b",repo:"plotroom",branch:"main"};
  assert.equal((await github.octokit.repos.getBranch(query)).data.commit.sha, expected.sha);
  const history = {
    targetBranch:"main", query:"query pullRequestsSince(...) { history(first: $num, after: $cursor) { } }",
  };
  await github.graphqlRequest(history);
  head = "b".repeat(40);
  await assert.rejects(github.octokit.repos.getBranch(query), /base differs/);
  await assert.rejects(github.octokit.git.getRef({owner:query.owner,repo:query.repo,ref:"heads/main"}), /notes base differs/);
  await assert.rejects(github.graphqlRequest({...history,cursor:"page2"}), /history is not from reviewed main/);
});

test("proposal freezes its one reviewed stable plan", async () => {
  const item = {
    headRefName: "release-please--branches--main--components--plotroom",
    version: {toString: () => "0.1.0"},
  };
  const run = (proposals) => propose(() => ({attempt: 1}), async () => ({
    buildPullRequests: async () => proposals,
    async createPullRequests() {
      assert.deepEqual(await this.buildPullRequests(), [item]);
      return [{number:7}];
    },
  }));
  assert.deepEqual(await run([item]), [{number:7}]);
  await assert.rejects(run([item, item]), /one stable root proposal/);
  assert.deepEqual(await run([]), []);
});

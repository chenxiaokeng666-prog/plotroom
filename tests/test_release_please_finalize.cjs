"use strict";

const assert = require("node:assert/strict");
const test = require("node:test");
const {finalize, propose, pinProposalBase} = require("../deploy/release_please_ops.cjs");

const expected = {sha: "a".repeat(40), version: "0.1.0", tag: "v0.1.0", pr: "7"};
const approval = {state: "missing", attempt: 1};
const candidate = () => ({
  path: ".",
  sha: expected.sha,
  tag: {toString: () => expected.tag, version: {toString: () => expected.version}},
  pullRequest: {number: 7},
  notes: "Reviewed release",
});
const created = {path: ".", sha: expected.sha, tagName: expected.tag, version: expected.version, prNumber: 7};

test("creates one frozen plan and verifies the receipt", async () => {
  const release = candidate();
  let checks = 0;
  let plans = 0;
  let writes = 0;
  let receipt = false;
  const gate = () => {checks++; return approval;};
  const manifest = {
    buildReleases: async () => {plans++; return [release];},
    async createReleases() {
      writes++;
      assert.deepEqual(await this.buildReleases(), [release]);
      return [created];
    },
  };
  const proof = await finalize(expected, gate, async () => manifest, () => {receipt = true;});
  assert.deepEqual(proof, {
    release_created: "true", release_verified: "true", sha: expected.sha,
    tag_name: expected.tag, version: expected.version, ci_attempt: "1",
  });
  assert.equal(checks, 2);
  assert.equal(plans, 1);
  assert.equal(writes, 1);
  assert.equal(receipt, true);
});

for (const [label, releases] of [
  ["missing", []],
  ["extra", [candidate(), candidate()]],
  ["wrong SHA", [{...candidate(), sha: "b".repeat(40)}]],
  ["wrong tag", [{...candidate(), tag: {...candidate().tag, toString: () => "v2.0.0"}}]],
  ["wrong version", [{...candidate(), tag: {...candidate().tag, version: {toString: () => "0.2.0"}}}]],
  ["different PR", [{...candidate(), pullRequest: {number: 8}}]],
  ["non-root", [{...candidate(), path: "other"}]],
  ["draft", [{...candidate(), draft: true}]],
  ["prerelease", [{...candidate(), prerelease: true}]],
  ["force-tag", [{...candidate(), forceTag: true}]],
]) {
  test(`refuses ${label} release evidence before writes`, async () => {
    await assert.rejects(finalize(expected, () => approval, async () => ({
      buildReleases: async () => releases,
      createReleases: async () => assert.fail("write called"),
    }), () => assert.fail("receipt called")), /exactly the reviewed root release/);
  });
}

for (const changed of [{...approval, attempt: 2}, {...approval, state: "released"}]) {
  test(`refuses changed approval ${JSON.stringify(changed)}`, async () => {
    const gates = [approval, changed];
    await assert.rejects(finalize(expected, () => gates.shift(), async () => ({
      buildReleases: async () => [candidate()],
      createReleases: async () => assert.fail("write called"),
    }), () => assert.fail("receipt called")), /changed/);
  });
}

test("a verified existing release hands off without revisiting writes", async () => {
  const outputs = await finalize(expected, () => ({...approval, state: "released"}),
    async () => assert.fail("plan called"), () => {});
  assert.equal(outputs.release_created, "false");
  assert.equal(outputs.release_verified, "true");
});

test("an exact existing tag can finish a partial release", async () => {
  const outputs = await finalize(expected, () => ({...approval, state: "tag-only"}), async () => ({
    buildReleases: async () => [candidate()],
    createReleases: async () => [created],
  }), () => {});
  assert.equal(outputs.release_created, "true");
});

test("missing write receipt blocks handoff", async () => {
  await assert.rejects(finalize(expected, () => approval, async () => ({
    buildReleases: async () => [candidate()],
    createReleases: async () => [],
  }), () => assert.fail("receipt called")), /did not report/);
});

test("registry inputs are withheld when the GitHub tag receipt fails", async () => {
  await assert.rejects(finalize(expected, () => approval, async () => ({
    buildReleases: async () => [candidate()],
    createReleases: async () => [created],
  }), () => {throw new Error("receipt refused");}), /receipt refused/);
});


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
  const run = (proposals) => propose(() => approval, async () => ({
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

test("an existing release repairs an interrupted label transition", async () => {
  let repaired = false;
  const existing = {...approval, state:"released", pending:false, tagged:false};
  const proof = await finalize(expected, () => existing,
    async () => assert.fail("cannot plan a duplicate release"),
    () => assert.equal(repaired, true),
    async (state) => { assert.equal(state, existing); repaired = true; });
  assert.equal(proof.release_created, "false");
});

test("a tag-only recovery trusts the checked tag rather than the target commitish echo", async () => {
  const proof = await finalize(expected, () => ({...approval, state:"tag-only"}), async () => ({
    buildReleases: async () => [candidate()],
    createReleases: async () => [{...created, sha:"main"}],
  }), () => {});
  assert.equal(proof.sha, expected.sha);
});

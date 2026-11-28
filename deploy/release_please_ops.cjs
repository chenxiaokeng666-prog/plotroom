"use strict";

// The locked Release Please CLI distribution plans and writes the operation.
// Each mode freezes its approved plan so the writer cannot re-plan on main.
const {execFileSync} = require("node:child_process");
const {appendFileSync} = require("node:fs");
const path = require("node:path");

const PROPOSAL_BRANCH = "release-please--branches--main--components--plotroom";
const STABLE = /^(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)$/;

function checkApproval(approval) {
  if (!Number.isSafeInteger(approval.attempt) || approval.attempt < 1) {
    throw new Error("invalid Release Please approval evidence");
  }
}

function sameAttempt(initial, fresh) {
  if (initial.attempt !== fresh.attempt) {
    throw new Error("the reviewed CI attempt changed");
  }
}

function pinProposalBase(github, expectedSha) {
  const contents = github.getFileContentsOnBranch.bind(github);
  github.getFileContentsOnBranch = (file, ref) =>
    contents(file, ref === "main" ? expectedSha : ref);
  const request = github.graphqlRequest.bind(github);
  github.graphqlRequest = async (args) => {
    if (args.targetBranch !== "main" || !args.query.startsWith("query pullRequestsSince(")) {
      return request(args);
    }
    const history = "history(first: $num, after: $cursor) {";
    const query = args.query.replace(history, `oid\n${history}`);
    if (query === args.query) throw new Error("unexpected Release Please history query");
    const result = await request({...args, query});
    if (result?.repository?.ref?.target?.oid !== expectedSha) {
      throw new Error("proposal history is not from reviewed main");
    }
    return result;
  };
  const git = github.octokit.git;
  const getRef = git.getRef.bind(git);
  git.getRef = async (args) => {
    const result = await getRef(args);
    // The overflow notes branch uses Release Please's Git refs API.
    if (args.owner === "mgd43b" && args.repo === "plotroom" && args.ref === "heads/main" &&
        result.data.object.sha !== expectedSha) {
      throw new Error("proposal notes base differs from reviewed main");
    }
    return result;
  };
  const api = github.octokit.repos;
  const branch = api.getBranch.bind(api);
  api.getBranch = async (args) => {
    const result = await branch(args);
    // code-suggester uses this result as the parent of the proposal commit.
    if (args.owner === "mgd43b" && args.repo === "plotroom" && args.branch === "main" &&
        result.data.commit.sha !== expectedSha) {
      throw new Error("proposal writer base differs from reviewed main");
    }
    return result;
  };
}

async function propose(gate, plan) {
  const initial = gate();
  checkApproval(initial);
  const manifest = await plan();
  const proposals = await manifest.buildPullRequests();
  if (proposals.length === 0) return [];
  const [pull] = proposals;
  const version = pull.version?.toString() ?? "";
  if (proposals.length !== 1 ||
      pull.headRefName !== PROPOSAL_BRANCH || pull.draft ||
      !STABLE.test(version) || version === "0.0.0" || version.length > 127) {
    throw new Error("Release Please must plan one stable root proposal");
  }
  sameAttempt(initial, gate());
  manifest.buildPullRequests = async () => proposals;
  return await manifest.createPullRequests();
}

function matches(release, expected) {
  return release.path === "." &&
    release.sha === expected.sha &&
    release.tag.toString() === expected.tag &&
    release.tag.version.toString() === expected.version &&
    String(release.pullRequest.number) === expected.pr &&
    !release.draft && !release.prerelease && !release.forceTag;
}

async function finalize(expected, gate, plan, verify, repair) {
  const initial = gate();
  checkApproval(initial);
  if (!["missing", "tag-only", "released"].includes(initial.state)) {
    throw new Error("invalid Release Please approval evidence");
  }
  let releaseCreated = false;
  if (initial.state !== "released") {
    const manifest = await plan();
    const releases = await manifest.buildReleases();
    if (releases.length !== 1 || !matches(releases[0], expected)) {
      throw new Error("Release Please must plan exactly the reviewed root release");
    }
    const fresh = gate();
    sameAttempt(initial, fresh);
    if (fresh.state !== initial.state) {
      throw new Error("the reviewed GitHub release state changed");
    }
    manifest.buildReleases = async () => releases;
    const created = await manifest.createReleases();
    if (created.length !== 1 || !created[0] || created[0].path !== "." ||
        created[0].tagName !== expected.tag ||
        (initial.state === "missing" && created[0].sha !== expected.sha) ||
        created[0].version !== expected.version ||
        String(created[0].prNumber) !== expected.pr) {
      throw new Error("Release Please did not report the reviewed release");
    }
    releaseCreated = true;
  } else if (initial.pending || initial.tagged === false) {
    // Release Please writes the release before changing its PR labels.
    const fresh = gate();
    sameAttempt(initial, fresh);
    if (fresh.state !== "released") throw new Error("the reviewed GitHub release state changed");
    await repair(fresh);
  }
  verify();
  return {
    release_created: String(releaseCreated),
    release_verified: "true",
    sha: expected.sha,
    tag_name: expected.tag,
    version: expected.version,
    ci_attempt: String(initial.attempt),
  };
}

async function main() {
  const env = process.env;
  const mode = process.argv[2];
  if (!["propose", "finalize"].includes(mode)) throw new Error("unsupported release mode");
  const expected = {
    sha: env.REVIEWED_SHA,
    tag: env.RELEASE_TAG,
    version: env.REVIEWED_VERSION,
    pr: env.RELEASE_PR,
  };
  const evidence = (command) => JSON.parse(execFileSync("python3", [
    "-Es", path.join(__dirname, "release_please_gate.py"), command,
    "--sha", expected.sha, "--version", expected.version, "--ci-run", env.CI_RUN,
    ...(mode === "finalize" ? ["--tag", expected.tag, "--release-pr", expected.pr] : []),
  ], {encoding: "utf8", stdio: ["ignore", "pipe", "inherit"], timeout: 120000}));
  const {GitHub, Manifest, VERSION, setLogger} =
    require(path.join(env.RUNNER_TEMP, "release-please", "node_modules", "release-please"));
  if (VERSION !== "17.6.0") throw new Error("unexpected Release Please version");
  // PR titles and release notes are contributor data, not workflow commands.
  const silent = () => {};
  setLogger({debug: silent, info: silent, warn: silent, error: silent, trace: silent});
  const client = () => GitHub.create({
    owner: "mgd43b", repo: "plotroom", defaultBranch: "main", token: env.GH_TOKEN,
  });
  const plan = async () => {
    const github = await client();
    if (mode === "propose") pinProposalBase(github, expected.sha);
    return Manifest.fromManifest(github, "main");
  };
  if (mode === "propose") {
    const proposals = await propose(() => evidence("propose"), plan);
    const numbers = proposals.map((pull) => pull.number).filter(Number.isSafeInteger);
    console.log(numbers.length ? `Release Please proposal: ${numbers.join(", ")}` : "Release Please proposal required no update");
    return;
  }
  const repair = async (state) => {
    const github = await client();
    const pr = Number(expected.pr);
    if (!state.tagged) await github.addIssueLabels(["autorelease: tagged"], pr);
    if (state.pending) await github.removeIssueLabels(["autorelease: pending"], pr);
  };
  const result = await finalize(expected, () => evidence("finalize"), plan, () => evidence("receipt"), repair);
  appendFileSync(env.GITHUB_OUTPUT, Object.entries(result).map(([key, value]) => `${key}=${value}\n`).join(""));
  console.log(`Verified GitHub release ${expected.tag} at ${expected.sha}`);
}

if (require.main === module) {
  main().catch((error) => {
    // Package/HTTP errors may include credentials or contributor-controlled text.
    const safe = /^(invalid Release Please approval evidence|unexpected Release Please history|proposal history|proposal notes base|proposal writer base|Release Please must plan|the reviewed CI attempt|the reviewed GitHub release state|Release Please did not report|unexpected Release Please)/;
    console.error(safe.test(error.message) ? error.message : "Release Please operation failed");
    process.exitCode = 1;
  });
}

module.exports = {finalize, propose, pinProposalBase};

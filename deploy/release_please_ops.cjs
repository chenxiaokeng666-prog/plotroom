"use strict";

// The locked Release Please CLI distribution plans and writes the operation.
// Each mode freezes its approved plan so the writer cannot re-plan on main.
const {execFileSync} = require("node:child_process");
const {createHash} = require("node:crypto");
const {appendFileSync} = require("node:fs");
const path = require("node:path");

const PENDING = "autorelease: pending";
const TAGGED = "autorelease: tagged";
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

function readChangelog(sha) {
  try {
    return new TextDecoder("utf-8", {fatal: true}).decode(execFileSync("git", [
      "--no-replace-objects", "show", "--end-of-options", `${sha}:CHANGELOG.md`,
    ], {maxBuffer: 1024 * 1024, stdio: ["ignore", "pipe", "ignore"], timeout: 30000}));
  } catch {
    throw new Error("the reviewed changelog could not be read from the reviewed commit");
  }
}

function changelogNotes(changelog, version) {
  const lines = changelog.replace(/\r\n/g, "\n").split("\n");
  const heading = /^## (?:([\d.]+)|\[([\d.]+)\]\(https:\/\/github\.com\/mgd43b\/plotroom\/compare\/v([\d.]+)\.\.\.v([\d.]+)\)) \((\d{4}-\d{2}-\d{2})\)$/;
  const versionLike = /^ {0,3}##[ \t]+\[?v?\d+\.\d/;
  const releaseLike = /^ {0,3}##[ \t]+(?:\[v?\d+\.\d+\.\d+|v?\d+\.\d+\.\d+(?:[-+][\w.+-]+)?[ \t]*(?:\(|\d{4}-\d{2}-\d{2}(?:[ \t]|$)|$))/;
  const sections = [];
  const versions = new Set();
  let fence;
  for (const [index, line] of lines.entries()) {
    const marker = line.match(/^ {0,3}(`{3,}|~{3,})(.*)$/);
    if (fence) {
      if (marker && marker[1][0] === fence[0] && marker[1].length >= fence.length &&
          /^[ \t]*$/.test(marker[2])) fence = undefined;
      continue;
    }
    if (marker && (marker[1][0] === "~" || !marker[2].includes("`"))) {
      fence = marker[1];
      continue;
    }
    // After the release starts, numeric titles may belong to the notes.
    if (!(sections.length ? releaseLike : versionLike).test(line)) continue;
    const match = line.match(heading);
    const entry = match?.[1] ?? match?.[2];
    if (!match || !STABLE.test(entry) || versions.has(entry) ||
        (match[2] && (!STABLE.test(match[3]) || match[4] !== entry)) ||
        !Number.isFinite(Date.parse(match[5])) ||
        new Date(match[5]).toISOString().slice(0, 10) !== match[5]) {
      throw new Error("the reviewed changelog has an invalid or ambiguous release heading");
    }
    versions.add(entry);
    sections.push({index, version: entry});
  }
  if (fence) throw new Error("the reviewed changelog has an unclosed code fence");
  if (sections[0]?.version !== version || changelog.includes("\0")) {
    throw new Error("the reviewed changelog does not start with the reviewed release");
  }
  const {index} = sections[0];
  const end = sections[1]?.index ?? lines.length;
  if (!lines.slice(index + 1, end).some((line) => line.trim())) {
    throw new Error("the reviewed changelog has no notes for the reviewed release");
  }
  return lines.slice(index, end).join("\n").trimEnd();
}

async function planFinalization(github, Manifest, expected, notes) {
  const contents = github.getFileContentsOnBranch.bind(github);
  github.getFileContentsOnBranch = (file, ref) =>
    contents(file, ref === "main" ? expected.sha : ref);
  const pulls = github.pullRequestIterator.bind(github);
  github.pullRequestIterator = async function* (branch, status, limit, includeFiles) {
    if (branch !== "main" || status !== "MERGED" || includeFiles !== false) {
      throw new Error("unexpected Release Please merged PR query");
    }
    let found = false;
    // Keep the planner's scan bound. A competing pending merge within
    // the scan is unsafe even when its PR body is unparseable.
    for await (const pull of pulls(branch, status, limit, includeFiles)) {
      if (!pull.labels.includes(PENDING)) continue;
      if (String(pull.number) !== expected.pr || found) {
        throw new Error("another merged PR is pending Release Please finalization");
      }
      if (pull.sha !== expected.sha || pull.baseBranchName !== "main" ||
          pull.headBranchName !== PROPOSAL_BRANCH) {
        throw new Error("the planner did not find the reviewed Release Please merge");
      }
      found = true;
      yield {...pull, body: `---\n\n## [${expected.version}]\n\n---`};
    }
  };
  const manifest = await Manifest.fromManifest(github, "main");
  const releases = await manifest.buildReleases();
  if (releases.length !== 1 || !matches(releases[0], expected)) {
    throw new Error("Release Please must plan exactly the reviewed root release");
  }
  return {...releases[0], notes};
}

function exactReceipt(initial, fresh, bodySha256, releaseId) {
  sameAttempt(initial, fresh);
  if (fresh.state !== "released" || !Number.isSafeInteger(fresh.release_id) ||
      fresh.release_id < 1) {
    throw new Error("GitHub did not verify the reviewed release and tag");
  }
  if (releaseId !== undefined && fresh.release_id !== releaseId) {
    throw new Error("the verified GitHub release receipt changed");
  }
  if (fresh.release_body_sha256 !== bodySha256) {
    throw new Error("the verified GitHub release body differs from the reviewed changelog");
  }
  return fresh;
}

async function finalize(expected, gate, {loadNotes, plan, create, addTagged, removePending}) {
  const initial = gate();
  checkApproval(initial);
  if (!["missing", "tag-only", "released"].includes(initial.state)) {
    throw new Error("invalid Release Please approval evidence");
  }
  const notes = loadNotes();
  const bodySha256 = createHash("sha256").update(notes, "utf8").digest("hex");
  let releaseCreated = false;
  let receipt;
  if (initial.state === "released") {
    const observed = exactReceipt(initial, initial, bodySha256);
    receipt = exactReceipt(initial, gate(), bodySha256, observed.release_id);
  } else {
    const release = await plan(notes);
    const fresh = gate();
    sameAttempt(initial, fresh);
    if (fresh.state !== initial.state || !fresh.pending) {
      throw new Error("the reviewed GitHub release state changed");
    }
    let created;
    try {
      created = await create(release);
      releaseCreated = true;
    } catch {
      // The request might have reached GitHub. Never call the writer again here.
      console.log("Release creation response failed. Checking the remote release and tag.");
    }
    receipt = exactReceipt(initial, gate(), bodySha256, created?.id);
    if (releaseCreated && (!created || created.id !== receipt.release_id ||
        created.tagName !== expected.tag || created.draft !== false ||
        (initial.state === "missing" && created.sha !== expected.sha))) {
      throw new Error("the writer response does not match the verified GitHub release");
    }
  }

  const releaseId = receipt.release_id;
  const recheck = () => exactReceipt(initial, gate(), bodySha256, releaseId);
  if (!receipt.tagged) {
    try {
      await addTagged();
    } catch {
      throw new Error("could not add the tagged label to the reviewed release PR");
    }
    receipt = recheck();
    if (!receipt.tagged) throw new Error("the reviewed release PR is missing the tagged label");
  }
  if (receipt.pending) {
    try {
      await removePending();
    } catch {
      throw new Error("could not remove the pending label from the reviewed release PR");
    }
    receipt = recheck();
  }
  if (!receipt.tagged || receipt.pending) {
    throw new Error("the reviewed release PR labels are inconsistent");
  }
  return {
    release_created: String(releaseCreated),
    release_verified: "true",
    sha: expected.sha,
    tag_name: expected.tag,
    version: expected.version,
    ci_attempt: String(initial.attempt),
  };
}

function finalizationOperations(github, Manifest, expected, loadChangelog = readChangelog) {
  const pr = Number(expected.pr);
  return {
    loadNotes: () => changelogNotes(loadChangelog(expected.sha), expected.version),
    plan: (notes) => planFinalization(github, Manifest, expected, notes),
    create: (release) => github.createRelease(release),
    addTagged: () => github.addIssueLabels([TAGGED], pr),
    removePending: () => github.removeIssueLabels([PENDING], pr),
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
  ], {encoding: "utf8", stdio: ["ignore", "pipe", mode === "propose" ? "inherit" : "ignore"], timeout: 120000}));
  const {GitHub, Manifest, VERSION, setLogger} =
    require(path.join(env.RUNNER_TEMP, "release-please", "node_modules", "release-please"));
  if (VERSION !== "17.6.0") throw new Error("unexpected Release Please version");
  // PR titles and release notes are contributor data, not workflow commands.
  const silent = () => {};
  setLogger({debug: silent, info: silent, warn: silent, error: silent, trace: silent});
  const client = () => GitHub.create({
    owner: "mgd43b", repo: "plotroom", defaultBranch: "main", token: env.GH_TOKEN,
  });
  if (mode === "propose") {
    const plan = async () => {
      const github = await client();
      pinProposalBase(github, expected.sha);
      return Manifest.fromManifest(github, "main");
    };
    const proposals = await propose(() => evidence("propose"), plan);
    const numbers = proposals.map((pull) => pull.number).filter(Number.isSafeInteger);
    console.log(numbers.length ? `Release Please proposal: ${numbers.join(", ")}` : "Release Please proposal required no update");
    return;
  }
  const github = await client();
  const gate = () => {
    try {
      return evidence("finalize");
    } catch {
      throw new Error("Release Please could not verify reviewed approval and GitHub receipt");
    }
  };
  const result = await finalize(expected, gate, finalizationOperations(github, Manifest, expected));
  appendFileSync(env.GITHUB_OUTPUT, Object.entries(result).map(([key, value]) => `${key}=${value}\n`).join(""));
  console.log(`Verified GitHub release ${expected.tag} at ${expected.sha}`);
}

if (require.main === module) {
  main().catch((error) => {
    // Package/HTTP errors may include credentials or contributor-controlled text.
    const safe = /^(invalid Release Please approval evidence|proposal (history|notes base|writer base)|Release Please (must plan|could not verify)|the reviewed (CI attempt|GitHub release state|changelog|release PR|merge)|the (planner|verified GitHub release|writer response)|could not (add|remove) the |GitHub did not verify|another merged PR|unexpected Release Please)/;
    console.error(safe.test(error.message) ? error.message : "Release Please operation failed");
    process.exitCode = 1;
  });
}

module.exports = {finalizationOperations, finalize, propose, pinProposalBase};

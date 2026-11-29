---
id: 5
type: story
title: "Publish the chart"
parent: epic-helm-chart
covers: [R1]
after: [1, 1.11]
refined: true
hitl: true
risk: low
tracker_id: "125"
remote: "https://github.com/mgd43b/plotroom/issues/125"
tracker_status: done
---

# Publish the chart

## Description

The release workflow publishes the chart as an OCI artifact to ghcr.io next to the image, with the chart's maintainer contact set to the owner's public identity; the owner allows the workflow to push it and makes the first-pushed chart package public.

## Requirements

Verify: A release publishes the chart to ghcr.io, and helm install from that OCI reference on kind, with no registry credentials, passes /readyz.

## References

- parent — _bmad-output/initiative-orchestration-control-plane/tickets/epic-helm-chart/epic-helm-chart.md

## Notes

- Making the chart package public is a publishing step that stays with mgd43b when its time comes.

### Public OCI chart acceptance (2026-11-29)

- [Candidate 46224429347](https://github.com/mgd43b/plotroom/actions/runs/46224429347) attempt 1 and artifact 15295252603 bound the chart to reviewed main `6549f1c580ec07e9bdf2e6196a8402d150eca726` and [green main CI attempt 1](https://github.com/mgd43b/plotroom/actions/runs/46223819340). The approved chart archive SHA-256 is `798cab753927ac799e9522b9b2b75c1668c614dd9abc7e0b683a11b6303d3c0f`.
- [Promotion 46273989735](https://github.com/mgd43b/plotroom/actions/runs/46273989735) attempt 1 published chart 0.1.0 at `oci://ghcr.io/mgd43b/charts/plotroom`. The anonymous public pull matched the approved archive bytes and OCI manifest `sha256:18214af6c7b9b8b47bdd5235c9f437bec9ca38bc0ffa11d024f3a41f1b46a00e`. GHCR package and version IDs are 17398446 and 1658601568.
- A fresh kind cluster installed from that exact public chart digest without registry credentials, pulled the unchanged pinned application image `ghcr.io/mgd43b/plotroom:0.1.0@sha256:04b98397d15586fa37e7f77d5b15f35ad937282ec4cdb9fa090c4e3aa86540f3`, and returned HTTP 200 from `/readyz`. The first emulated amd64 control plane failed during bootstrap. The successful disposable fixture used a native ARM64 control plane and Docker emulation for the unchanged amd64 application image. Both fixtures were removed. The acceptance used the public chart and image without republishing.

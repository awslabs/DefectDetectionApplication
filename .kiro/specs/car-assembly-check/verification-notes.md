# Verification notes: car-assembly-check

Evidence for the USER tasks of `tasks.md`, filed under the section names the tasks give. Task 23.1 completes this file. Times are UTC. Evidence files named below without a path are in the run directory `/home/ubuntu/github/jp5/main/.agents/tasks/DefectDetectionApplication-docs-car-assembly-check-data-training-2026-11-27/`; its `live-log.md` lists every AWS call.

## Dataset

The records of tasks 1.0, 1.1, 1.1b and 1.1c (owner inputs, `r1`, `r2`'s persisted record, the r3 outcome) are not written here yet; they belong to 23.1.

### Labeling on the job of record (task 1.2)

- Job of record: `labeling-485efbd9`, `car-assembly-instances-r2` (O17 (A), 0.13). Use case `reinvent` (`92e67861-8596-4497-b941-fbc394512528`), `labeling_backend = DDA`, `task_type = InstanceSegmentation`, `label_set = ["front_fender", "rear_fender", "roof"]`, images `s3://dda-usecase-reinvent-326334468650-us-west-2/assembly-photos/`, `image_count = 70`, `skipped_object_count = 0`, team `team-1cf6846c-3ad9-4cb2-9861-52785e902150`.
- Labeled by the Data_Labeler `Ryan`. The manifest's per-line `creation-date` runs from 2026-11-27 16:46:29 to 19:42:58 UTC.
- Completion, read 2026-11-27 19:55:58 UTC from the persisted job record with `aws dynamodb get-item --table-name dda-portal-labeling-jobs --key '{"job_id":{"S":"labeling-485efbd9"}}' --consistent-read --profile dda-usw2 --region us-west-2` (read-only): `status = Completed`, `submitted_count = 70` of `image_count = 70`, `completed_at` 1795808584 (2026-11-27 19:43:04 UTC), `blocked = false`.
- The run's brief named `aws sagemaker describe-labeling-job --labeling-job-name labeling-485efbd9` for this read. It returns `ValidationException: Requested resource not found` (19:53:49 UTC), because a DDA-backend labeling job is a Portal record, not a SageMaker Ground Truth job.

### Labeled manifest (task 1.3)

- Job `labeling-485efbd9`, name `car-assembly-instances-r2`, completed 2026-11-27 19:43:04 UTC.
- URI `s3://dda-usecase-reinvent-326334468650-us-west-2/labeled/labeling-485efbd9/output.manifest`, equal to the job record's `output_manifest_s3_uri`. Object (`head-object`, 19:55:26 UTC): 2,898,306 bytes, `LastModified` 2026-11-27 19:43:05 UTC, ETag `4979e36ffb88332a7d9366cff4da0964`.
- Downloaded 2026-11-27 19:56:12 UTC to `/home/ubuntu/github/jp5/main/.agents/tasks/DefectDetectionApplication-docs-car-assembly-check-data-training-2026-11-27/output.manifest`: 2,898,306 bytes, 70 lines, MD5 equal to the ETag, sha256 `b8f261c5b3755bab10b79ea8cb0119cce8470da2063364742b1a7c06d3905051`.
- Every line has `type = groundtruth/instance-segmentation`, `job-name = car-assembly-instances-r2`, `human-annotated = yes` and the class-map `{0: front_fender, 1: rear_fender, 2: roof}`. One line has no annotations: the empty tray `b236a70b`.

## Labels

### Task 3.1, first report (2026-11-27)

Inputs: the labeled manifest of 1.3 (sha256 `b8f261c5…5051`) and the Triage_File `/home/ubuntu/github/jp5/main/.agents/tasks/car-assembly-check/placement-triage.csv` (sha256 `da138d442a95427f725b64134c6b67dda3ca24552bd146a05de38374cae4bb0d`, unchanged since the re-confirmation of 0.10(a) at 05:29 UTC). Both commands ran with `python3` (3.9.5) from the worktree root.

1. `python3 datasets/assembly_triage.py --triage <triage>` (19:56:33 UTC): exit 0, nothing listed. Known_Good 37 / Fail_Set 33 / Occluded_Correct 0, the sizes of 0.10(a). Full output: `3.1-assembly_triage.txt`.
2. `python3 datasets/check_assembly_manifests.py --labeled <output.manifest> --triage <triage> --expect-lines 70` (19:56:39 UTC): **exit 1**. The shape checks pass on all 70 lines; the count rule fails on 6 images. Output, verbatim (also `3.1-check_assembly_manifests.txt`):

```
labeled: 70 lines from /home/ubuntu/github/jp5/main/.agents/tasks/DefectDetectionApplication-docs-car-assembly-check-data-training-2026-11-27/output.manifest
shape: 70 lines parsed, 0 failures; 1 lines with zero annotations
triage: Known_Good 37 / Fail_Set 33 / Occluded_Correct 0
counts: 6 failures
FAILED (6):
  line 9 (616kamr4-30c3ebf559f24521835ea7cfd2e72235-1794344242676.jpg): front_fender: 2 labeled, piece_counts says 1 [verdict=incorrect, piece_counts=front_fender=1;rear_fender=1;roof=1, confidence=high, notes="roof-top view (set A orientation): fenders SWAPPED: nose piece (yellow) in LEFT pocket, tab piece (black) in RIGHT pocket (bare pocket floor visible above the tab piece's notch at the right end); roof (blue) seated; extra blue piece partly in frame at the left image edge, outside the car outline"] -- cannot tell whether the label or the triage row is wrong
  line 10 (616kamr4-31d8bb5c7cf14c7eb892e7df2ac400d8-1794344108442.jpg): front_fender: 1 labeled, piece_counts says 2; rear_fender: 1 labeled, piece_counts says 0 [verdict=incorrect_and_missing, piece_counts=front_fender=2;rear_fender=0;roof=1, confidence=high, notes='roof-top view (set A orientation): two nose pieces (black LEFT, yellow RIGHT): a second front_fender sits in the LEFT (rear) pocket; no rear_fender present; roof (blue) seated; two front-fender (nose) pieces; no tab piece anywhere'] -- cannot tell whether the label or the triage row is wrong
  line 29 (616kamr4-9ec91b1c645c460a88740bc5a1d1b2c2-1794344249632.jpg): rear_fender: 0 labeled, piece_counts says 1 [verdict=incorrect_and_missing, piece_counts=front_fender=0;rear_fender=1;roof=1, confidence=low, notes='roof-bottom view (raw camera orientation, rotated 180 deg vs set A): hand holds a dark fender piece hovering over the LEFT (front) pocket, not seated; RIGHT (rear) pocket empty; yellow roof seated. Held piece read as the tab/rear piece from its visible notched lower corner (thumb covers the end) - if it is the nose piece instead, swap to misplaced=front_fender, missing=rear_fender. Extra blue piece partly in frame at the right image edge'] -- cannot tell whether the label or the triage row is wrong
  line 50 (anomaly_-616kamr4-075f4047ca504348a178ccf55aded7f5-1794424837637.jpg): front_fender: 0 labeled, piece_counts says 1 [verdict=incorrect, piece_counts=front_fender=1;rear_fender=1;roof=1, confidence=medium, notes='roof-bottom view (raw camera orientation, rotated 180 deg vs set A): black tab (rear) piece seated in the LEFT (front) pocket; yellow nose-shaped piece at the RIGHT pocket is lifted/displaced by a hand (not seated); yellow roof seated'] -- cannot tell whether the label or the triage row is wrong
  line 51 (anomaly_-616kamr4-20cab28fac1348729a5bef5f58af4474-1794424876904.jpg): front_fender: 1 labeled, piece_counts says 0; rear_fender: 1 labeled, piece_counts says 2 [verdict=incorrect_and_missing, piece_counts=front_fender=0;rear_fender=2;roof=1, confidence=high, notes='roof-bottom view (raw camera orientation, rotated 180 deg vs set A): two black tab (rear) pieces, one in each fender pocket (bare floor wedge at both ends); no nose piece; yellow roof seated'] -- cannot tell whether the label or the triage row is wrong
  line 53 (anomaly_-616kamr4-36361d7ec32f4e3cad8842d208a410eb-1794424949472.jpg): front_fender: 1 labeled, piece_counts says 0; rear_fender: 1 labeled, piece_counts says 2 [verdict=incorrect_and_missing, piece_counts=front_fender=0;rear_fender=2;roof=1, confidence=high, notes='roof-bottom view (raw camera orientation, rotated 180 deg vs set A): all pieces black; two tab (rear) pieces, one in each fender pocket (floor wedge at both ends); no nose piece; roof seated'] -- cannot tell whether the label or the triage row is wrong
```

Per image (counts are `front_fender;rear_fender;roof`). The script prints only its summary and the failures, so this table comes from the script's own functions, `check_assembly_manifests.shape_checks` and `assembly_triage.Triage.multiplicity_rule`, called on the same two files. `3.1-per-image.txt` adds each instance's class, box and area.

| Line | Image | Set | Verdict | `unlabeled_stray` | Expected (`piece_counts`) | Labeled | Result |
|---|---|---|---|---|---|---|---|
| 1 | `616kamr4-0c53be4b4bed49c3ace92b8ddea759db-1794343736630.jpg` | Known_Good | correct | 0 | 1;1;1 | 1;1;1 | match |
| 2 | `616kamr4-1699e476b4a44b298fb1782a4587ffac-1794343882246.jpg` | Known_Good | correct | 0 | 1;1;1 | 1;1;1 | match |
| 3 | `616kamr4-18c81d9f08494830b8fd8ebba2095dea-1794344309157.jpg` | Fail_Set | incorrect | 0 | 1;1;1 | 1;1;1 | match |
| 4 | `616kamr4-20b1996dc39042868e1762a1affab08b-1794343859272.jpg` | Known_Good | correct | 0 | 1;1;1 | 1;1;1 | match |
| 5 | `616kamr4-232f9ab26c664baf8f021d55937257ae-1794343805701.jpg` | Known_Good | correct | 0 | 1;1;1 | 1;1;1 | match |
| 6 | `616kamr4-25cd63135740418aab47b748827e664c-1794343926392.jpg` | Known_Good | correct | 0 | 1;1;1 | 1;1;1 | match |
| 7 | `616kamr4-285cc0447fd048daa931356e94c48bc5-1794343992274.jpg` | Known_Good | correct | 0 | 1;1;1 | 1;1;1 | match |
| 8 | `616kamr4-2fcca437b18a45059aa648456015dcaa-1794344130520.jpg` | Known_Good | correct | 0 | 1;1;1 | 1;1;1 | match |
| 9 | `616kamr4-30c3ebf559f24521835ea7cfd2e72235-1794344242676.jpg` | Fail_Set | incorrect | 1 | 1;1;1 | 2;1;1 | **differs** |
| 10 | `616kamr4-31d8bb5c7cf14c7eb892e7df2ac400d8-1794344108442.jpg` | Fail_Set | incorrect_and_missing | 0 | 2;0;1 | 1;1;1 | **differs** |
| 11 | `616kamr4-34c4a8687d1b445f8bde33b2450e2b2a-1794343906116.jpg` | Known_Good | correct | 0 | 1;1;1 | 1;1;1 | match |
| 12 | `616kamr4-38ed42ac2eb44d058a8781a3ab0be31e-1794344296562.jpg` | Fail_Set | incorrect | 0 | 1;1;1 | 1;1;1 | match |
| 13 | `616kamr4-3efc3ecb6b5c4d7e844625bdc174b4f9-1794343963415.jpg` | Known_Good | correct | 0 | 1;1;1 | 1;1;1 | match |
| 14 | `616kamr4-3fee67ea1db041fe9576199782e0cc32-1794344387058.jpg` | Fail_Set | incorrect | 0 | 1;1;1 | 1;1;1 | match |
| 15 | `616kamr4-4d5f4076e0ec48f89ed4c2eb1aa700e5-1794344074320.jpg` | Known_Good | correct | 0 | 1;1;1 | 1;1;1 | match |
| 16 | `616kamr4-4fdc5ea680d7451082b78e7d03513b34-1794344158627.jpg` | Known_Good | correct | 0 | 1;1;1 | 1;1;1 | match |
| 17 | `616kamr4-519afa0b1fa44b21a7ac31648048aadf-1794343816674.jpg` | Known_Good | correct | 0 | 1;1;1 | 1;1;1 | match |
| 18 | `616kamr4-5659c384f0aa46a2b0e5a770f1adc8e3-1794344031719.jpg` | Known_Good | correct | 0 | 1;1;1 | 1;1;1 | match |
| 19 | `616kamr4-6194fb8a29eb4585b63a9be8dfe3b0c9-1794344148823.jpg` | Known_Good | correct | 0 | 1;1;1 | 1;1;1 | match |
| 20 | `616kamr4-636e9e17a71f41458e93dff6c3048287-1794344366519.jpg` | Fail_Set | incorrect | 0 | 1;1;1 | 1;1;1 | match |
| 21 | `616kamr4-63c3bed825f24aab8db2e5de08fb7ac7-1794344264595.jpg` | Fail_Set | incorrect | 1 | 1;1;1 | 1;1;1 | match |
| 22 | `616kamr4-6bf7d19a9fb14b7baae572b389d41b61-1794344038437.jpg` | Known_Good | correct | 0 | 1;1;1 | 1;1;1 | match |
| 23 | `616kamr4-717bdf83e37c4d258399837e87c5153c-1794343972284.jpg` | Known_Good | correct | 0 | 1;1;1 | 1;1;1 | match |
| 24 | `616kamr4-7cb6572e49b048299acf51c346d81077-1794343797536.jpg` | Known_Good | correct | 0 | 1;1;1 | 1;1;1 | match |
| 25 | `616kamr4-80a77693f47345c493cf9243f0d3d3fa-1794343866847.jpg` | Known_Good | correct | 0 | 1;1;1 | 1;1;1 | match |
| 26 | `616kamr4-81011a0b2c9e41af840231e1208732f9-1794343986019.jpg` | Known_Good | correct | 0 | 1;1;1 | 1;1;1 | match |
| 27 | `616kamr4-87efcbb46d794275a8f6d4e2a2bedb55-1794343889112.jpg` | Known_Good | correct | 0 | 1;1;1 | 1;1;1 | match |
| 28 | `616kamr4-999d012aecd74811aa1ee7a47a9f80c0-1794343758618.jpg` | Known_Good | correct | 0 | 1;1;1 | 1;1;1 | match |
| 29 | `616kamr4-9ec91b1c645c460a88740bc5a1d1b2c2-1794344249632.jpg` | Fail_Set | incorrect_and_missing | 1 | 0;1;1 | 0;0;1 | **differs** |
| 30 | `616kamr4-9f3c26a50838492991717a2e7e830e27-1794343920629.jpg` | Known_Good | correct | 0 | 1;1;1 | 1;1;1 | match |
| 31 | `616kamr4-b46107f4166145fbac41507d6283fb9a-1794343931477.jpg` | Known_Good | correct | 0 | 1;1;1 | 1;1;1 | match |
| 32 | `616kamr4-b911c6a164374a66ab85cdb85f6f4638-1794344334944.jpg` | Fail_Set | incorrect | 0 | 1;1;1 | 1;1;1 | match |
| 33 | `616kamr4-bda5aa7a247f41c391fb13cb6d26ffe6-1794344055410.jpg` | Known_Good | correct | 0 | 1;1;1 | 1;1;1 | match |
| 34 | `616kamr4-beb72469ef83445ab7ec3ace2927d339-1794344208582.jpg` | Fail_Set | incorrect | 1 | 1;1;1 | 1;1;1 | match |
| 35 | `616kamr4-c3889f8226684c24b0551b88b3f8417d-1794344227042.jpg` | Known_Good | correct | 1 | 1;1;1 | 1;1;1 | match |
| 36 | `616kamr4-c7a6ac8b3ef1418d8ccfad95ec6ee582-1794344348148.jpg` | Fail_Set | incorrect | 0 | 1;1;1 | 1;1;1 | match |
| 37 | `616kamr4-d2a03de864e24638916f415f0ee889c6-1794344016631.jpg` | Known_Good | correct | 0 | 1;1;1 | 1;1;1 | match |
| 38 | `616kamr4-dc7bf42a2918456e8292622f0db38b33-1794344196793.jpg` | Known_Good | correct | 1 | 1;1;1 | 1;1;1 | match |
| 39 | `616kamr4-dc86b0bcb91947f498acb71965f9b5ba-1794343945841.jpg` | Known_Good | correct | 0 | 1;1;1 | 1;1;1 | match |
| 40 | `616kamr4-dfdedb11f5764bdf8cc5a795334bba64-1794343939927.jpg` | Known_Good | correct | 0 | 1;1;1 | 1;1;1 | match |
| 41 | `616kamr4-e5a317cc871a416e8df470974d42f6f3-1794344142233.jpg` | Known_Good | correct | 0 | 1;1;1 | 1;1;1 | match |
| 42 | `616kamr4-e799c43c69cf4720b7cf0281d9d76049-1794343842625.jpg` | Known_Good | correct | 0 | 1;1;1 | 1;1;1 | match |
| 43 | `616kamr4-eb7b5271cdbd4ecc8b3dd5b526ea7b51-1794343782906.jpg` | Known_Good | correct | 0 | 1;1;1 | 1;1;1 | match |
| 44 | `616kamr4-f24b1c45564a4b368f8c4a9d2054939a-1794344181725.jpg` | Known_Good | correct | 0 | 1;1;1 | 1;1;1 | match |
| 45 | `616kamr4-f336da54fa5b47a392e23e441afa9c78-1794343828900.jpg` | Known_Good | correct | 0 | 1;1;1 | 1;1;1 | match |
| 46 | `616kamr4-fad39a5a9d8e471bb73b1f83316804ab-1794344287976.jpg` | Known_Good | correct | 0 | 1;1;1 | 1;1;1 | match |
| 47 | `616kamr4-fbfee8943df743f6a5f9f254fcc0515b-1794344234960.jpg` | Fail_Set | incorrect | 1 | 1;1;1 | 1;1;1 | match |
| 48 | `616kamr4-fcd4628dba324cf8a44007aa1d397c5c-1794344326441.jpg` | Known_Good | correct | 0 | 1;1;1 | 1;1;1 | match |
| 49 | `616kamr4-ff787a14bd034634b35b68bedc601429-1794343675124.jpg` | Known_Good | correct | 0 | 1;1;1 | 1;1;1 | match |
| 50 | `anomaly_-616kamr4-075f4047ca504348a178ccf55aded7f5-1794424837637.jpg` | Fail_Set | incorrect | 0 | 1;1;1 | 0;1;1 | **differs** |
| 51 | `anomaly_-616kamr4-20cab28fac1348729a5bef5f58af4474-1794424876904.jpg` | Fail_Set | incorrect_and_missing | 0 | 0;2;1 | 1;1;1 | **differs** |
| 52 | `anomaly_-616kamr4-2794c3832efa453082e9178a4185c4b8-1794424911677.jpg` | Fail_Set | incorrect | 0 | 1;1;1 | 1;1;1 | match |
| 53 | `anomaly_-616kamr4-36361d7ec32f4e3cad8842d208a410eb-1794424949472.jpg` | Fail_Set | incorrect_and_missing | 0 | 0;2;1 | 1;1;1 | **differs** |
| 54 | `anomaly_-616kamr4-40ea7a5c6f944841af93fa0ba987c8ba-1794424859738.jpg` | Fail_Set | incorrect_and_missing | 0 | 0;2;1 | 0;2;1 | match |
| 55 | `anomaly_-616kamr4-4c0ffabcd9c9441cb32455bc76c9013f-1794424786445.jpg` | Fail_Set | incorrect_and_missing | 0 | 1;0;1 | 1;0;1 | match |
| 56 | `anomaly_-616kamr4-4d2a0759492745d0b4ff2e5edbb56a48-1794424997340.jpg` | Fail_Set | incorrect_and_missing | 0 | 1;0;0 | 1;0;0 | match |
| 57 | `anomaly_-616kamr4-5339fb6bd8f649e3bd04f1e161361bd5-1794424851460.jpg` | Fail_Set | incorrect | 0 | 1;1;1 | 1;1;1 | match |
| 58 | `anomaly_-616kamr4-69b1386b84714714a68374212da228b2-1794424801134.jpg` | Fail_Set | incorrect | 0 | 1;1;1 | 1;1;1 | match |
| 59 | `anomaly_-616kamr4-77dd8d24c24b4f82afec4aac5fd9a4e9-1794425010659.jpg` | Fail_Set | incorrect_and_missing | 0 | 1;0;1 | 1;0;1 | match |
| 60 | `anomaly_-616kamr4-8c3400aefb1947909c1a85cc188923dd-1794424827095.jpg` | Fail_Set | incorrect_and_missing | 0 | 0;2;1 | 0;2;1 | match |
| 61 | `anomaly_-616kamr4-ac414a009b3b4e45b4d3b285d8b5b0e8-1794424894452.jpg` | Fail_Set | incorrect | 0 | 1;1;1 | 1;1;1 | match |
| 62 | `anomaly_-616kamr4-b236a70bdf46469d85561f6fd571dedb-1794424988386.jpg` | Fail_Set | missing | 0 | 0;0;0 | 0;0;0 | match |
| 63 | `anomaly_-616kamr4-b5842e226ded428dae6a86cca41807a7-1794424936449.jpg` | Fail_Set | incorrect | 0 | 1;1;1 | 1;1;1 | match |
| 64 | `anomaly_-616kamr4-b834c7a986704b1ca72e7458a6f5da23-1794425017628.jpg` | Fail_Set | incorrect_and_missing | 0 | 1;0;1 | 1;0;1 | match |
| 65 | `anomaly_-616kamr4-c0a0e7f4c02c4c34a10e809a7f9e676d-1794424941851.jpg` | Fail_Set | incorrect | 0 | 1;1;1 | 1;1;1 | match |
| 66 | `anomaly_-616kamr4-c4aca2ea676e455288a14b4c504d7c6b-1794424984683.jpg` | Fail_Set | incorrect_and_missing | 0 | 0;1;1 | 0;1;1 | match |
| 67 | `anomaly_-616kamr4-d13d98e7dafd4bc2938566b79330bf9a-1794424867721.jpg` | Fail_Set | incorrect | 0 | 1;1;1 | 1;1;1 | match |
| 68 | `anomaly_-616kamr4-e1c5a92691f74d808ec87cd067117a31-1794424980854.jpg` | Fail_Set | incorrect_and_missing | 0 | 0;1;1 | 0;1;1 | match |
| 69 | `anomaly_-616kamr4-ee8754ebed1a47109bd4635e0fe3c055-1794424815304.jpg` | Fail_Set | incorrect | 0 | 1;1;1 | 1;1;1 | match |
| 70 | `anomaly_-616kamr4-f118bc6f3738484ba105b05b05997a36-1794424821210.jpg` | Fail_Set | incorrect | 0 | 1;1;1 | 1;1;1 | match |

All 37 Known_Good images match. The six that differ are all Fail_Set rows.

What the overlays show for the six (`3.1-flagged/line<NN>-<id>.jpg` draws the labeled masks on the colour image; `3.1-flagged/corners-*.jpg` crops the outer end of each fender pocket at full resolution). These are observations for the owner, not a decision; the script cannot tell whether the label or the row is wrong. Positions are in the Training_Orientation (roof pocket at the top). On the matching images a tab piece shows a steep notch to a ledge with bare pocket floor above it, and a nose piece a long gentle slope with no ledge (line 1 `0c53be4b`; lines 54 `40ea7a5c` and 60 `8c3400ae` for two tab pieces).

| Line | Image | Expected | Labeled | Observation |
|---|---|---|---|---|
| 9 | `30c3ebf5` | 1;1;1 | 2;1;1 | The yellow nose piece in the LEFT pocket carries two `front_fender` polygons (mask IoU 0.968). The classes follow the shapes. The stray blue piece at the left edge is not labeled, as the policy says. |
| 10 | `31d8bb5c` | 2;0;1 | 1;1;1 | The black piece in the LEFT pocket is labeled `rear_fender`. Its outline is a long slope with no ledge, like the nose pieces, which matches the row's "two nose pieces". |
| 29 | `9ec91b1c` | 0;1;1 | 0;0;1 | The dark piece held by a hand over the RIGHT pocket has no polygon. The hand rule (0.10(c)) says to outline its visible part. The row itself is `confidence = low` on that piece's class. |
| 50 | `075f4047` | 1;1;1 | 0;1;1 | The yellow nose piece lifted by a hand over the LEFT pocket has no polygon (the same hand rule). |
| 51 | `20cab28f` | 0;2;1 | 1;1;1 | The black piece in the LEFT pocket is labeled `front_fender`. Its outline is a long slope with no ledge and no bare floor above it, unlike the LEFT tab pieces of lines 54 and 60. The row says two tab pieces with a floor wedge at both ends. |
| 53 | `36361d7e` | 0;2;1 | 1;1;1 | The same as line 51: the LEFT piece, labeled `front_fender`, has the nose outline; the row says two tab pieces. |

Fixes: the owner's decision, pending. Final set sizes: recorded when the check exits 0.

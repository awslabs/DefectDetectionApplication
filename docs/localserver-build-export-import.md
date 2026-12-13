# Copy a LocalServer build to another AWS account without rebuilding

Two tools in `scripts/localserver-build-transfer/` move one published version
of a LocalServer component, for example
`aws.edgeml.dda.LocalServer.arm64JP7` `1.0.60`, from one AWS account to
another:

- `export_localserver_build.py` copies the build out of the account that holds
  it, into a folder.
- `import_localserver_build.py` creates the same build in another account from
  a copy of that folder in S3.

You carry the folder from one to the other yourself, by uploading it to an S3
bucket of the destination account. The two accounts need no trust between
them. Neither side needs Docker, a build server or a particular CPU
architecture, because the images are copied as the files a registry stores,
through the AWS API.

Use it when a build that exists in one of your accounts should run on devices
of another of your accounts, and a rebuild there would cost hours or would not
produce the same build. The tools do not publish anything: every bucket and
registry they touch is private to the account of the credentials they run
with.

## What is copied

A build is what a device needs to run one version of the component.

| Part | In the account that holds the build | In the export folder |
|------|-------------------------------------|----------------------|
| Recipe | The Greengrass component version | `recipe.json`, as Greengrass returns it |
| S3 artifact: a zip with the Compose file and the host scripts | `s3://dda-component-<region>-<account-id>/<component>/<version>/<file>.zip` | `artifacts/<file>.zip` |
| Container images | `dda/flask-app` and `dda/react-webapp` in the account's private ECR registry, under the tag `<variant>-<version>` (for example `arm64JP7-1.0.60`) | One OCI image layout per image under `images/` |

The import keeps the component name, the version, the repository names, the
image tags, the key of the S3 artifact, and the digest of every image: the
tagged manifest, the manifests below it and every blob are the same bytes as
in the source registry. Portal features check a minimum LocalServer version
per target, and model and workflow components depend on the LocalServer by
name, so an imported build has to keep both.

Only two things in the recipe name the source account, and the import replaces
exactly these: the registry host (twice in the `Install` script and once in
each image artifact) and the name of the component bucket (in the S3
artifact). The import stops if the recipe still names the source account after
that.

The tools handle LocalServer components (`aws.edgeml.dda.LocalServer` and its
variants) that were published with their images in ECR, which is how the
publish scripts publish every LocalServer. They refuse a recipe of any other
shape.

## What you need

- Python 3.9 or later with `boto3` wherever a tool runs. AWS CloudShell comes
  with Python 3 and `boto3`.
- For the export: credentials for the account that holds the build, and free
  disk space for the build. A Jetson build is between 6 and 16 GB.
- For the import: credentials for the destination account. The import needs
  almost no disk, because it copies from S3 to ECR in parts.
- The folder `scripts/localserver-build-transfer/` from this repository
  wherever a tool runs. Each tool loads `localserver_build_transfer.py` from
  its own folder, so keep the three files together.

Both tools take the Region as an argument and never fall back to the Region of
the profile or the environment. The permissions each one needs are listed
under [Permissions](#permissions).

## 1. Export

Run this with credentials for the account that holds the build:

```bash
python3 scripts/localserver-build-transfer/export_localserver_build.py \
  --region us-east-1 \
  --component aws.edgeml.dda.LocalServer.arm64JP7 \
  --version 1.0.60 \
  --output-dir ~/localserver-build-exports
```

The build goes to `<output-dir>/<component>-<version>`:

```
aws.edgeml.dda.LocalServer.arm64JP7-1.0.60/
├── export-description.json
├── recipe.json
├── artifacts/
│   └── aws.edgeml.dda.LocalServer.arm64JP7-aarch64.zip
└── images/
    └── dda/
        ├── flask-app/        # oci-layout, index.json, blobs/sha256/<sha256>
        └── react-webapp/
```

`export-description.json` names the component and its version, the account,
Region, registry and bucket the build came from, and for each image its
repository, tag, digest, the size ECR reports for it, its manifests and, when
the image carries a BuildKit provenance attestation, the source commit it was
built from. It also lists the size and sha256 of every other file. The import
reads it first.

Things to know:

- Always name the version. The export never picks a latest version, because
  the same component can receive test builds at any time.
- The export only reads. One side effect remains: reading an image manifest
  makes ECR record a pull time on that image.
- The S3 artifact is read with the caller's account asserted as the bucket
  owner, and it must have the digest Greengrass recorded in the recipe.
- Every manifest and blob is checked against its digest as it is written.
  Before the description is written, every file is read back from disk and
  compared. A folder that has an `export-description.json` is therefore a
  complete export.
- If an export stops, run the same command again. Blobs that are already in
  the folder are checked and kept. A complete export is never overwritten:
  remove the folder to export the same build again.
- The download address ECR hands out for each blob is a presigned URL. The
  tool neither prints nor stores it.

Check an export at any later time, for example before uploading it. This makes
no AWS call:

```bash
python3 scripts/localserver-build-transfer/export_localserver_build.py \
  --verify ~/localserver-build-exports/aws.edgeml.dda.LocalServer.arm64JP7-1.0.60
```

It fails if a file is missing, if a file is in the folder that the description
does not list, or if a size or sha256 differs.

## 2. Upload the folder to the destination account

Upload the folder of one build, as it is, to a bucket that the destination
account owns. With credentials for the destination account:

```bash
aws s3 sync ~/localserver-build-exports/aws.edgeml.dda.LocalServer.arm64JP7-1.0.60 \
  s3://<staging-bucket>/localserver-builds/aws.edgeml.dda.LocalServer.arm64JP7-1.0.60 \
  --region <region>
```

Keep the bucket private, with Block Public Access on. The export holds the
application and the third-party software of its base images, which for the
Jetson targets includes NVIDIA software under NVIDIA's license terms. It is
meant for your own accounts, not for publication.

## 3. Import

Run the import with credentials for the destination account. First with
`--dry-run`, which runs every check and writes nothing:

```bash
python3 scripts/localserver-build-transfer/import_localserver_build.py \
  --region <region> \
  --account <destination-account-id> \
  --source s3://<staging-bucket>/localserver-builds/aws.edgeml.dda.LocalServer.arm64JP7-1.0.60 \
  --dry-run
```

The dry run lists what the import will write, with the digest each image
tag will get. Compare those digests with the export folder you kept, as
[Check the result](#4-check-the-result) describes, and then run the same
command without `--dry-run`.

`--region` must be the Region the devices are registered in. A core device
pulls a private ECR image only from its own Region, and Greengrass does not
create a component whose S3 artifact is in another Region. `--account` is the
account you mean to import into: the import stops when the credentials belong
to another one.

### The checks

Nothing is written until all of these have passed:

1. The credentials belong to `--account`.
2. That account owns the staging bucket and the component bucket
   `dda-component-<region>-<account-id>`. Every S3 call asserts the bucket
   owner, so a bucket of that name in another account is refused and never
   read or written. The component bucket must also be in `--region`. The
   import asks S3 where the bucket is and does not go by its name, because
   the AWS SDK follows a bucket to the Region it is in and would write
   there. The staging bucket may be in any Region: it is only read.
3. Every file the description lists is in the staging folder with its recorded
   size, and the recipe and the image manifests fit the description.
4. The component version does not exist in the destination.
5. No higher version of the component exists there. The Portal offers the
   highest version as the latest, so an import below it would not be what
   **Create Deployment** proposes. Pass `--accept-higher-version` to import
   anyway.
6. Neither image tag exists, even with the same digest, and the S3 artifact
   does not exist.
7. Every staged file has the sha256 the export recorded. This reads the whole
   staged copy once.

A failed check ends the run with exit status 3 and the list of what failed.
What is in the way in the destination (the component bucket and checks 4 to 6)
is reported together. The import never overwrites and never deletes: a second
import of the same build is refused and changes nothing.

### What the import writes

In this order:

1. The repositories `dda/flask-app` and `dda/react-webapp`, with the default
   settings, if they are missing.
2. The blobs of each image, copied from S3 to ECR in the part size ECR names.
   Blobs a repository already has are skipped. Each blob is hashed again while
   it is copied, and ECR checks its digest when the upload completes.
3. The manifests below the tagged one (the image manifest and the attestation
   manifest of an image index), each with its digest and without a tag.
4. The tagged manifest of each image. The tag is checked again right before.
5. The S3 artifact, at the same key, with its sha256 for S3 to verify. The
   key is checked again right before, and the put carries `If-None-Match: *`,
   so S3 itself refuses it if an object has appeared there. botocore older
   than 1.35.2 does not know that condition, and then only the check right
   before applies.
6. The component version, from the recipe with the registry and the bucket of
   the destination. The import waits until Greengrass reports it `DEPLOYABLE`.
7. The tag `dda-portal:managed=true` on the component, which is what makes the
   Portal list it.

At the end the import lists everything it wrote. `--jobs N` sets how many
files are checked or copied at a time (default 4).

| Exit status | Meaning |
|-------------|---------|
| 0 | Imported, or with `--dry-run` every check passed |
| 1 | Stopped on an error. What was written until then is listed |
| 2 | Usage error |
| 3 | Refused by a check. Nothing was written |

### Where to run it

Anywhere with Python, `boto3` and credentials for the destination account. In
AWS CloudShell, a session ends after 20 to 30 minutes without keyboard or
pointer input, even while a process runs. Keep the session active while a
large build is imported, or run the import on a machine of your own.

## 4. Check the result

Take the image digests to compare with from the exporting side: the
`export-description.json` in the export folder you kept, or the same
`describe-images` command in the account and Region the build came from. Do
not take them from the staged copy. The import checks the staged files
against the description that was uploaded with them, which shows that the
copy is intact, not that it is the build you exported.

With credentials for the destination account, in the Region of the import:

```bash
# The "digest" of that image in the export-description.json of the export
# folder you kept. The same for dda/react-webapp.
aws ecr describe-images --region <region> \
  --repository-name dda/flask-app --image-ids imageTag=arm64JP7-1.0.60 \
  --query 'imageDetails[0].imageDigest'

# DEPLOYABLE
aws greengrassv2 describe-component --region <region> \
  --arn arn:aws:greengrass:<region>:<account-id>:components:aws.edgeml.dda.LocalServer.arm64JP7:versions:1.0.60 \
  --query status.componentState

# "dda-portal:managed": "true"
aws greengrassv2 list-tags-for-resource --region <region> \
  --resource-arn arn:aws:greengrass:<region>:<account-id>:components:aws.edgeml.dda.LocalServer.arm64JP7
```

The Portal lists private components by this tag, so the component appears on
**Components** for a UseCase of that account and Region. No Portal database
record is needed.

## What the destination account must have

- The component bucket `dda-component-<region>-<account-id>`, located in
  that Region. A Portal deploy creates it. See
  [Component artifact bucket](../README.md#component-artifact-bucket), which
  also has the commands to create it by hand. The import does not create it.
- Devices whose role may pull from the `dda/*` repositories of their own
  account and read the component bucket. The current station setup grants
  both. If a deployment fails on a device with an ECR or S3 access error, see
  [Edge Device Issues](../README.md#edge-device-issues).

## If an import stops

The import prints what it wrote before it stopped.

- **It stopped before the image tags** (while copying blobs, for example):
  run the same command again. The blobs that arrived are found and skipped.
- **It stopped after an image tag was put**: the next run refuses, because
  the tag exists. Fix the cause, remove the image tags and the S3 object that
  the stopped run listed, and run it again. The copied blobs stay in the
  repository and are not copied again.

  ```bash
  # Only the tags the import reported, and only if the digest is the one it reported.
  aws ecr batch-delete-image --region <region> \
    --repository-name dda/flask-app --image-ids imageTag=arm64JP7-1.0.60
  aws ecr batch-delete-image --region <region> \
    --repository-name dda/react-webapp --image-ids imageTag=arm64JP7-1.0.60

  # Only if the import reported that it put the object.
  aws s3api delete-object --region <region> --expected-bucket-owner <account-id> \
    --bucket dda-component-<region>-<account-id> \
    --key aws.edgeml.dda.LocalServer.arm64JP7/1.0.60/aws.edgeml.dda.LocalServer.arm64JP7-aarch64.zip
  ```

- **The component version was created but is `FAILED`**: a component version
  cannot be changed. Delete it with
  `aws greengrassv2 delete-component --region <region> --arn <version-arn>`,
  remove the image tags and the object as above, fix the cause and run the
  import again.
- **The component version was created, and only the Portal tag is missing**
  (the import listed `created component version` but not `tagged`): if the
  import stopped because the version was not `DEPLOYABLE` yet, check it again
  with `describe-component` as in [Check the result](#4-check-the-result).
  Once it is `DEPLOYABLE`, set the tag by hand:
  `aws greengrassv2 tag-resource --region <region> --resource-arn <component-arn> --tags dda-portal:managed=true`.

## Limits

- One build per run. Export and import each version of each target on its
  own.
- When the ECR API is called directly, a layer goes up in at most 4,200 parts
  of at most 10 MiB, so a single layer can be at most 42,000 MiB
  ([Amazon ECR service quotas](https://docs.aws.amazon.com/AmazonECR/latest/userguide/service-quotas.html)).
- The import does not change device roles, deployments or Portal settings,
  and does not record where a build came from. Keep the export folder, whose
  description says so.
- Two tags of one repository in a single recipe, images outside the account's
  private registry, and artifacts other than S3 objects and ECR images are
  not supported.

## Permissions

The export only reads:

| Service | Actions |
|---------|---------|
| STS | `sts:GetCallerIdentity` |
| Greengrass | `greengrass:GetComponent` |
| S3 | `s3:GetObject` on the component bucket |
| ECR | `ecr:DescribeImages`, `ecr:BatchGetImage`, `ecr:GetDownloadUrlForLayer` |

The import:

| Service | Actions |
|---------|---------|
| STS | `sts:GetCallerIdentity` |
| S3, staging bucket | `s3:ListBucket`, `s3:GetObject` |
| S3, component bucket | `s3:ListBucket`, `s3:GetObject`, `s3:PutObject` |
| ECR | `ecr:DescribeRepositories`, `ecr:CreateRepository`, `ecr:DescribeImages`, `ecr:BatchCheckLayerAvailability`, `ecr:InitiateLayerUpload`, `ecr:UploadLayerPart`, `ecr:CompleteLayerUpload`, `ecr:PutImage` |
| Greengrass | `greengrass:ListComponentVersions`, `greengrass:CreateComponentVersion`, `greengrass:DescribeComponent`, `greengrass:TagResource` |

## Tests

The tools are tested against an in-memory AWS, so the tests need no
credentials and make no AWS call. From the repository root:

```bash
python3 -m pytest --noconftest test/backend-test/localserver_build_export_import
```

With `boto3` installed, the tests also compare every request the tools make,
and every response the in-memory AWS gives, with the service models that
botocore ships. Without it those tests skip.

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

A third file, `upload_and_import_localserver_build.py`, runs the upload, the
import and the checks of the result as
[one command](#upload-import-and-check-in-one-command).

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
  almost no disk, because it copies from S3 to ECR in parts. It does need
  the network: every byte of the build passes through the machine it runs
  on, so run it close to the destination Region. See
  [Where to run it](#where-to-run-it).
- The folder `scripts/localserver-build-transfer/` from this repository
  wherever a tool runs. Each tool loads `localserver_build_transfer.py` from
  its own folder, and the one-command script loads the import tool, so keep
  the four files together.

Both tools take the Region as an argument and never fall back to the Region of
the profile or the environment. The permissions each one needs are listed
under [Permissions](#permissions).

No step needs a device or a device name. A build is imported into an account
and a Region, and any device of the build's target that is registered there
can deploy the imported version.

### Credentials

The tools and the script use the credentials of the shell they run in, as the
AWS CLI does.

- **A profile.** For a tool, set `AWS_PROFILE=<name>` for the command. The
  one-command script takes `--profile <name>`.
- **Exported access keys win over `AWS_PROFILE`.** If the shell has
  `AWS_ACCESS_KEY_ID` exported, those keys are used and the profile is not.
  Exported keys do not refresh: once they have expired, every call fails with
  `ExpiredToken`, although the profile would still work. Remove them with
  `unset AWS_ACCESS_KEY_ID AWS_SECRET_ACCESS_KEY AWS_SESSION_TOKEN`. The
  script's `--profile` leaves them aside for its own run and does not change
  the shell.
- **A sign-in that runs out.** The credentials of a profile refresh for as
  long as the sign-in behind the profile lasts. When it has run out, sign in
  again, with `aws login --profile <name>` or `aws sso login --profile
  <name>`, whichever the profile uses, and start the command again. Every
  step can be started again: see [If an import stops](#if-an-import-stops).
  From an EC2 instance, the upload, the dry run and the import of a 15.9 GB
  build took about ten minutes together.
- **A profile that the AWS CLI can use and the tools cannot.** The tools use
  `boto3`. An installed `boto3` that is older than the profile's kind of
  sign-in finds no credentials in it. Then give the shell the keys of the
  profile, and use no profile:
  `eval "$(aws configure export-credentials --profile <name> --format env)"`.
  These keys do not refresh.
- **The account.** The import and the script take the destination account as
  `--account`, and stop before any write when the credentials belong to
  another one.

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
  Before the description is written, every file is synced to the disk,
  dropped from the page cache, read back and compared. A file that was just
  written is otherwise read back from memory, which shows what was written
  and not what the disk holds. A folder that has an
  `export-description.json` is therefore a complete export that has reached
  the disk.
- The export says where the read-back came from. Linux counts the bytes it
  fetches from storage for a process, and the export prints that count:
  `Read back <size> from the disk: the kernel fetched <size> from storage
  for it`. If the count is below the size of the files, the line says that
  not all of them came from the disk. That happens in a folder that the
  kernel keeps in memory, such as a `tmpfs`. macOS and Windows neither drop
  a file from the page cache nor count, and there the line says that it is
  not known where the bytes came from.
- If an export stops, run the same command again. Blobs that are already in
  the folder are checked and kept. A complete export is never overwritten:
  remove the folder to export the same build again.
- The download address ECR hands out for each blob is a presigned URL. The
  tool neither prints nor stores it.

The export ends with three checksums, in the form `sha256sum` prints them in
the export folder:

```
sha256 of the description, the recipe and the S3 artifact. An import of this export prints the same lines:
  <sha256>  export-description.json
  <sha256>  recipe.json
  <sha256>  artifacts/aws.edgeml.dda.LocalServer.arm64JP7-aarch64.zip
Export complete: <number> files, <size>, in <folder>
```

Keep the folder. The first of the three lines is what an import is compared
with: the description lists the sha256 of every other file, so a copy with
the same description is a copy of this export. `--verify`, below, prints the
lines again at any time.

Check an export at any later time, for example before uploading it. This makes
no AWS call:

```bash
python3 scripts/localserver-build-transfer/export_localserver_build.py \
  --verify ~/localserver-build-exports/aws.edgeml.dda.LocalServer.arm64JP7-1.0.60
```

It syncs every file, drops it from the page cache and reads it, as the export
does, and prints the same count and the same three checksums. It fails if a
file is missing, if a file is in the folder that the description does not
list, or if a size or sha256 differs.

## Upload, import and check in one command

`upload_and_import_localserver_build.py` runs sections 2 to 4 below as one
command. Run it with credentials for the destination account, on the machine
that holds the export folder, from a directory outside that folder:

```bash
python3 scripts/localserver-build-transfer/upload_and_import_localserver_build.py \
  --export-dir ~/localserver-build-exports/aws.edgeml.dda.LocalServer.arm64JP7-1.0.60 \
  --region <region> \
  --account <destination-account-id> \
  --staging-bucket <staging-bucket>
```

Add `--profile <name>` to take the credentials from a profile. The script
takes no device name.

| Step | What it does | It stops when |
|------|--------------|---------------|
| 1. Credentials | Asks STS which account the credentials belong to | They do not work, or they belong to another account than `--account` |
| 2. Staging bucket | Asks S3 for the bucket, with `--account` asserted as its owner, reads the Region S3 names for it and its Block Public Access settings, and shows the bucket policy | The bucket does not exist, another account owns it, it is in another Region than `--region`, or one of the four settings is off |
| 3. Upload | Sends the files of the export to `s3://<staging-bucket>/localserver-builds/<component>-<version>`, the description last. A file that is staged with its size, and is not older there than in the folder, is not sent again. Every request asserts the bucket owner | A file of the export is not staged afterwards |
| 4. Dry run | Runs the import with `--dry-run` and with `--expect-description-sha256`, taken from the export folder | A check of the import fails. Nothing was written |
| 5. Import | Runs the import. Its output also goes to `import-<component>-<version>-<time>.log` in the current directory | The import stops. The log lists what was written |
| 6. Check the result | Compares both image tags with the digest and the size the export recorded, the state of the component version with `DEPLOYABLE`, the Portal tag, the sha256 of the S3 artifact, and the recipe with the exported one in which the registry and the bucket are those of the destination | A line says `DIFFERENT` |

Each comparison prints one line, `OK` or `DIFFERENT`. A run that went through
ends with `DONE.` and exit status 0.

| Exit status | Meaning |
|-------------|---------|
| 0 | Uploaded, imported, and every check of the result passed |
| 1 | Stopped. The last lines say at which step and what to do |
| 2 | Usage error |
| 3 | The import refused, in the dry run or after it. It wrote nothing |

Things to know:

- **The export folder is what the result is compared with.** The script takes
  the name of the build, the digests, the sizes and the checksums from the
  `export-description.json` and the `recipe.json` in `--export-dir`, and none
  from the staged copy. It hands the sha256 of that description to the
  import, so a staged copy that is not a copy of the folder is refused.
- **It can be started again at any point.** The upload sends what is missing.
  The dry run writes nothing and shows where the destination stands. If it
  passes, the import goes on and skips the blobs that have arrived. If it
  refuses with `already exists`, the build may be imported already: see the
  next point, and [If an import stops](#if-an-import-stops).
- **`--check-only` runs steps 1 and 6 only**, for a build that is imported
  already. It only reads, and it needs no staging bucket.
- **A second run on an imported build changes nothing.** It finds every file
  staged, the dry run refuses, and the run ends with exit status 3.
- **It never deletes.** The staged copy stays until you remove it. Keep it
  private for as long as it exists.
- **Where it runs.** The script runs the import on the machine that holds the
  export folder. The upload sends every byte once from there, and the import
  then moves every byte through the same machine again, as
  [Where to run it](#where-to-run-it) describes. If that machine is far from
  the destination Region, upload from there as in section 2, and run the
  import of section 3 in the destination Region.
- **The upload writes only in a Region you name.** The AWS SDK follows a
  bucket to the Region it is in, so the script asks S3 where the staging
  bucket is and uploads nothing if that is not `--region`. For a staging
  bucket in another Region, name that Region with `--staging-region`.
- `--staging-prefix <folder>` stages under another folder than
  `localserver-builds`. `--accept-higher-version` and `--jobs N` are passed on
  to the import.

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

`aws s3 sync` has no option that asserts who owns the bucket, and a bucket
name can belong to any account. Before the upload, see that the destination
account owns the bucket and that public access to it is blocked:

```bash
# True True True True
aws s3api get-public-access-block --region <region> --bucket <staging-bucket> \
  --expected-bucket-owner <destination-account-id> --output text \
  --query 'PublicAccessBlockConfiguration.[BlockPublicAcls,IgnorePublicAcls,BlockPublicPolicy,RestrictPublicBuckets]'
```

An error `(403)` means that another account owns the bucket, or that these
credentials may not read its settings: do not upload to it. If a setting is
`False`, or the bucket has no such configuration, this blocks public access:

```bash
aws s3api put-public-access-block --region <region> --bucket <staging-bucket> \
  --expected-bucket-owner <destination-account-id> \
  --public-access-block-configuration BlockPublicAcls=true,IgnorePublicAcls=true,BlockPublicPolicy=true,RestrictPublicBuckets=true
```

Block Public Access does not stop what the bucket policy grants to another
account. The one-command script makes both checks and shows the policy.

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
tag will get, and ends with the three checksum lines of the staged copy:

```
sha256 of the staged description, recipe and S3 artifact. The export printed the same lines if this is a copy of it:
  <sha256>  export-description.json
  <sha256>  recipe.json
  <sha256>  artifacts/aws.edgeml.dda.LocalServer.arm64JP7-aarch64.zip
Dry run: every check passed. Nothing was written.
```

Compare the first line with the one the export printed for the folder you
kept. The import checks every staged file against the staged description. If
that description is the exported one, every staged file is the exported one:
the recipe, the zip and both images. If it is another one, the staged copy
is not your export, although each of its files fits its description. The
image digests alone do not show this, because a recipe or a zip can be
replaced without touching an image.

To have the import make the comparison, give it the sha256 of the description
in the export folder:

```bash
python3 scripts/localserver-build-transfer/import_localserver_build.py \
  --region <region> \
  --account <destination-account-id> \
  --source s3://<staging-bucket>/localserver-builds/aws.edgeml.dda.LocalServer.arm64JP7-1.0.60 \
  --expect-description-sha256 <sha256-of-export-description.json> \
  --dry-run
```

It then refuses a staged copy whose description has another sha256, before it
reads any other staged file. Then run the same command without `--dry-run`.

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
3. The staged `export-description.json` has the sha256 given with
   `--expect-description-sha256`. Without that option this check is yours to
   make, with the checksum lines at the end of the checks.
4. Every file the description lists is in the staging folder with its recorded
   size, and the recipe and the image manifests fit the description.
5. The component version does not exist in the destination.
6. No higher version of the component exists there. The Portal offers the
   highest version as the latest, so an import below it would not be what
   **Create Deployment** proposes. Pass `--accept-higher-version` to import
   anyway.
7. Neither image tag exists, even with the same digest, and the S3 artifact
   does not exist.
8. Every staged file has the sha256 the export recorded. This reads the whole
   staged copy once.

A failed check ends the run with exit status 3 and the list of what failed.
What is in the way in the destination (the component bucket and checks 5 to 7)
is reported together. The import never overwrites and never deletes: a second
import of the same build is refused and changes nothing.

### What the import writes

In this order:

1. The repositories `dda/flask-app` and `dda/react-webapp`, with the default
   settings, if they are missing. Each is looked for once more right before
   it is created.
2. The blobs of each image, copied from S3 to ECR in the part size ECR names.
   Blobs a repository already has are skipped. Each blob is hashed again while
   it is copied, and ECR checks its digest when the upload completes.
3. The manifests below the tagged one (the image manifest and the attestation
   manifest of an image index), each with its digest and without a tag. A
   manifest that the repository holds already, because another build shares
   it, is left as it is and is not listed.
4. The tagged manifest of each image. The tag is checked again right before.
5. The S3 artifact, at the same key, with its sha256 for S3 to verify. The
   key is checked again right before, and the put carries `If-None-Match: *`,
   so S3 itself refuses it if an object has appeared there. botocore older
   than 1.35.2 does not know that condition, and then only the check right
   before applies.
6. The component version, from the recipe with the registry and the bucket of
   the destination. The request carries a client token, with which Greengrass
   creates one version even if the request arrives twice. The import waits
   until Greengrass reports the version `DEPLOYABLE`.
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

Every byte of a build passes through the machine that runs the import. The
import reads the whole staged copy from S3 once, to check the sha256 of every
file. It then reads each blob that a repository lacks a second time, in
parts, and sends each part to ECR. For a build of 16 GB that is up to 32 GB
down and 16 GB up. The import prints both amounts before it starts to read,
so a dry run shows them.

Run the import close to the destination Region: in AWS CloudShell in that
Region, or on an EC2 instance. From an EC2 instance, the dry run of a 15.9 GB
build took under two minutes and its import about seven. From a machine
elsewhere it takes as long as the connection needs for these amounts. At
100 Mbit/s down and 20 Mbit/s up that is about two and a half hours for
16 GB, by arithmetic.

The import needs Python, `boto3` and credentials for the destination account,
and almost no disk. In AWS CloudShell, a session ends after 20 to 30 minutes
without keyboard or pointer input, even while a process runs. Keep the session
active while a large build is imported.

The upload in step 2 is the one part that runs where the export folder is. It
sends every byte once.

## 4. Check the result

Take what you compare with from the exporting side: the export folder you
kept, with the three checksum lines the export printed, or the same commands
in the account and Region the build came from. Do not take it from the staged
copy. The import checks the staged files against the description that was
uploaded with them, which shows that the copy is intact, not that it is the
build you exported.

The one-command script makes every comparison of this section in its last
step, against the export folder, and makes them again with `--check-only`:

```bash
python3 scripts/localserver-build-transfer/upload_and_import_localserver_build.py \
  --export-dir ~/localserver-build-exports/aws.edgeml.dda.LocalServer.arm64JP7-1.0.60 \
  --region <region> \
  --account <destination-account-id> \
  --check-only
```

By hand, with credentials for the destination account, in the Region of the
import:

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

# The sha256 of the zip: the third checksum line of the export.
aws s3 cp --region <region> \
  s3://dda-component-<region>-<account-id>/aws.edgeml.dda.LocalServer.arm64JP7/1.0.60/aws.edgeml.dda.LocalServer.arm64JP7-aarch64.zip - \
  | sha256sum
```

The digest of an image tag covers every manifest and blob below it, so an
equal digest means the same image, byte for byte. It covers neither the
recipe nor the zip, which carry the lifecycle scripts, the Compose file and
the host scripts. The last command above compares the zip. For the recipe,
compare the one Greengrass returns in the destination with the exported one
in which the registry host and the bucket name are replaced by hand:

```bash
aws greengrassv2 get-component --region <region> \
  --arn arn:aws:greengrass:<region>:<account-id>:components:aws.edgeml.dda.LocalServer.arm64JP7:versions:1.0.60 \
  --recipe-output-format JSON --query recipe --output text | base64 -d > imported-recipe.json

# <source-registry> and <source-bucket> are "registry" and "bucket" under
# "source" in the export-description.json of the export folder.
sed -e 's#<source-registry>/#<account-id>.dkr.ecr.<region>.amazonaws.com/#g' \
    -e 's#s3://<source-bucket>/#s3://dda-component-<region>-<account-id>/#g' \
    ~/localserver-build-exports/aws.edgeml.dda.LocalServer.arm64JP7-1.0.60/recipe.json > expected-recipe.json

diff <(python3 -m json.tool --sort-keys expected-recipe.json) \
     <(python3 -m json.tool --sort-keys imported-recipe.json) \
  && echo "the recipe is the exported one with the registry and the bucket of the destination"
```

`diff` prints nothing when the two are the same. Greengrass computes the
`Digest` of the zip in the recipe itself, from the object in the destination's
bucket, so this comparison covers the zip a second time.

The Portal lists private components by the tag `dda-portal:managed`, so the
component appears on **Components** for a UseCase of that account and Region.
No Portal database record is needed.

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

The import prints what it wrote before it stopped. If it stopped while it
waited for the answer to a write, it names that write too:

```
ERROR: ...
Written before the import stopped:
  created repository dda/flask-app
  ...
Not known to be written. The import stopped while it waited for the answer to this write, so look before you repeat or remove anything. It would be listed as:
  created component version arn:aws:greengrass:<region>:<account-id>:components:aws.edgeml.dda.LocalServer.arm64JP7:versions:1.0.60
```

A write under `Not known to be written` may have been made. Look for it with
the commands of [Check the result](#4-check-the-result), and treat it as
written if it is there. A write that a service refused outright is not named
there: an error that answers a request sent once means that nothing was
written.

- **It stopped before the image tags** (while copying blobs, for example):
  run the same command again. The blobs that arrived are found and skipped.
- **It stopped after an image tag was put**: the next run refuses, because
  the tag exists. Fix the cause, remove the image tags and the S3 object that
  the stopped run listed as written, or named as not known to be written, and
  run it again. The copied blobs stay in the repository and are not copied
  again.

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
  (the import listed `created component version` but not `tagged`, or it
  named the version as not known to be written and the version exists): if
  the import stopped because the version was not `DEPLOYABLE` yet, check it
  again with `describe-component` as in
  [Check the result](#4-check-the-result).
  Once it is `DEPLOYABLE`, set the tag by hand:
  `aws greengrassv2 tag-resource --region <region> --resource-arn <component-arn> --tags dda-portal:managed=true`.

### Requests that are sent twice

The AWS SDK sends a request again when the answer to it was lost, for example
because the connection closed. The first request may have arrived and
written. The second one then finds that write, and most services answer it
with an error. The import does not take that error for a refusal:

| The request that arrives twice creates | Answer to the second request | What the import does |
|-----------------------------------------|------------------------------|----------------------|
| A repository | `RepositoryAlreadyExistsException` | It looked for the repository right before and did not find it, so it counts the repository as its own, goes on and lists it |
| A manifest without a tag | `ImageAlreadyExistsException` | It looks for the manifest, finds it, goes on and lists it |
| An image tag | `ImageAlreadyExistsException` | It reads the tag. If the tag points at the digest of the build, it goes on and lists it. If not, it stops, and the tag is left as it is |
| The S3 artifact | `412 Precondition Failed`, because of `If-None-Match: *` | It reads the object. If it has the bytes of the artifact, it goes on and lists it. If not, it stops, and the object is left as it is |
| The component version | The result of the first request, because both carry one client token | It goes on and lists it |
| The Portal tag | Success | It goes on and lists it |
| A part of a blob | An error of ECR, such as `InvalidLayerPartException` | It stops. No tag exists yet: run the same command again |

When the import goes on after an error, it says so in one line that names the
error. If a second request is answered in another way, and the import cannot
see that its write is there, it stops and names the write under `Not known to
be written`.

The answers in the table are the ones the API references of ECR, S3 and
Greengrass give. They have not been provoked against AWS, because that takes
a lost answer. The tests show the import's side of it: against the in-memory
AWS, and with a botocore client whose first request ends in a closed
connection.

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

The one-command script, beyond what the import needs:

| Service | Actions |
|---------|---------|
| S3, staging bucket | `s3:GetBucketPublicAccessBlock`, `s3:GetBucketPolicy`, `s3:PutObject`, `s3:AbortMultipartUpload` |
| Greengrass | `greengrass:GetComponent`, `greengrass:ListTagsForResource` |

With `--check-only` it needs `sts:GetCallerIdentity`, `ecr:DescribeImages`,
`s3:GetObject` on the component bucket, and `greengrass:DescribeComponent`,
`greengrass:GetComponent` and `greengrass:ListTagsForResource`. Without
`s3:GetBucketPolicy` the script goes on and says that it could not read the
policy.

## Tests

The tools and the one-command script are tested against an in-memory AWS, so
the tests need no credentials and make no AWS call. From the repository root:

```bash
python3 -m pytest --noconftest test/backend-test/localserver_build_export_import
```

With `boto3` installed, the tests also compare every request the tools make,
and every response the in-memory AWS gives, with the service models that
botocore ships. They also run the import with clients of `boto3` whose
answers are canned, to see what botocore does when an answer is lost. Without
`boto3` those tests skip.

One test reads an export back and asks the kernel how many bytes it fetched
from storage for that. It skips on a file system or platform that does not
show a read from the disk.

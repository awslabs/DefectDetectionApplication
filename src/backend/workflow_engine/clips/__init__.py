#  Copyright 2025 Amazon Web Services, Inc.
#
#  Licensed under the Apache License, Version 2.0 (the "License");
#  you may not use this file except in compliance with the License.
#   You may obtain a copy of the License at
#
#       http://www.apache.org/licenses/LICENSE-2.0
#
#   Unless required by applicable law or agreed to in writing, software
#   distributed under the License is distributed on an "AS IS" BASIS,
#   WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
#  See the License for the specific language governing permissions and
#  limitations under the License.
#
"""Clips of deployed workflows (deployed-workflow-clip-playback).

A clip producer beside a deployed workflow publishes each finished clip,
an MP4 file with a small JSON record, into the clip folder of its
workflow, ``/aws_dda/clips/<workflow id>/``. LocalServer lists the
published clips, serves one with HTTP byte ranges, and keeps the whole
folder within a byte bound:

- :mod:`workflow_engine.clips.store`: the folder, the record
  (``dda.clip.v1``), and every open of a file under the clip root;
- :mod:`workflow_engine.clips.media`: the response that serves one clip;
- :mod:`workflow_engine.clips.retention`: the housekeeping thread that
  removes what is not a clip and enforces the bound;
- :mod:`workflow_engine.clips.uploader`: the clip uploader, which copies
  published clips to an S3 bucket while ``workflowClips.upload`` of the
  component configuration switches it on. The three modules above do not
  import it.

Everything in the folder is written by other processes and is treated as
untrusted input. No code of this package runs as part of a workflow run.
The contract for producers is in ``docs/workflow-clips.md``.
"""

/*
 *
 * Copyright 2025 Amazon Web Services, Inc.
 *
 * Licensed under the Apache License, Version 2.0 (the "License");
 * you may not use this file except in compliance with the License.
 *  You may obtain a copy of the License at
 *
 *      http://www.apache.org/licenses/LICENSE-2.0
 *
 *  Unless required by applicable law or agreed to in writing, software
 *  distributed under the License is distributed on an "AS IS" BASIS,
 *  WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
 * See the License for the specific language governing permissions and
 * limitations under the License.
 *
 */

/**
 * The Clips section of a deployed workflow's page
 * (deployed-workflow-clip-playback Requirements 8 to 10 and 18.3): the clips
 * that a producer published for the workflow on this device, in a table,
 * with one player above it. While the device uploads clips, the table has a
 * Cloud column with the state of each upload. Where the table is wider than
 * its place, it scrolls sideways and its Actions column stays in view.
 *
 * - `ClipsPanel` only asks the device for the list, every 10 s, and renders
 *   nothing while it has none. Most workflows have no producer, and their
 *   page stays as it was.
 * - `ClipsSection` holds the chosen clip and the filters, and reads the
 *   sign-in token. It is mounted only once there is a list.
 * - `ClipPlayer` renders the one `video` element of the page, with the
 *   browser's controls, and the clip's details.
 *
 * Every string of a clip's record is rendered as a React text child.
 */
import * as React from "react";
import format from "date-fns/format";
import {
  Alert,
  Box,
  Button,
  ColumnLayout,
  Container,
  Header,
  Link,
  Pagination,
  Select,
  SelectProps,
  SpaceBetween,
  StatusIndicator,
  Table,
  TableProps,
  TextFilter,
} from "@cloudscape-design/components";
import { useCollection } from "@cloudscape-design/collection-hooks";
import { useQuery } from "@tanstack/react-query";

import {
  WorkflowClip,
  WorkflowClipList,
  listRegistrationClips,
  registrationClipMediaUrl,
} from "api/WorkflowRegistrationAPI";
import useAuth from "components/auth/authHook";
import { loadStoredSession } from "components/auth/localSession";
import {
  DATE_SECOND_WITHOUT_TZ,
  DATE_TZ_OFFSET,
} from "components/date-time-format";
import EmptyTable from "components/empty-table/EmptyTable";
import {
  FacesMark,
  clipKindName,
  clipKinds,
  clipLabel,
  clipMatchesText,
  clipVersion,
  clipsCarryUpload,
  facesIndicator,
  facesMark,
  filterClips,
  flaggedText,
  formatClipBytes,
  formatClipLength,
  uploadIndicator,
  uploadReasonText,
} from "../clips";

/** How often the list of clips is asked for again. */
export const CLIPS_POLL_INTERVAL_MS = 10000;
/** Clips on one page of the table. */
export const CLIPS_PAGE_SIZE = 10;

/** The react-query key of a registration's clip list. */
export const clipsQueryKey = (registrationId: string): unknown[] => [
  "listRegistrationClips",
  registrationId,
];

/** Shown by the player when the clip is gone from the device. */
export const CLIP_REMOVED_MESSAGE =
  "This clip is no longer on the device. It was removed to keep the clip folder within its bound.";
/** Shown by the player when the browser reports any other error. */
export const CLIP_NOT_PLAYABLE_MESSAGE =
  "This clip cannot be played in this browser. You can download it instead.";

const ABSENT = "-";
const ANY_KIND: SelectProps.Option = { label: "Any kind", value: "" };
const FACES_OPTIONS: SelectProps.Option[] = [
  { label: "Any faces mark", value: "" },
  { label: facesIndicator("blurred").text, value: "blurred" },
  { label: facesIndicator("not-blurred").text, value: "not-blurred" },
  { label: facesIndicator("not-stated").text, value: "not-stated" },
];
/** The column the table is sorted by until the user chooses another. */
const STARTED_SORTING = { sortingField: "startTs" };
/** One instance for every render: the table finds its sorted column by it. */
const bySize = (a: WorkflowClip, b: WorkflowClip): number =>
  a.file.bytes - b.file.bytes;

function formatStarted(clip: WorkflowClip): string {
  return format(clip.startTs, DATE_SECOND_WITHOUT_TZ);
}

/** "1920 x 1080, h264, 59.94 fps" with the parts the record has. */
function pictureText(clip: WorkflowClip): string {
  const { width, height, codec, fps } = clip.file;
  const parts = [
    width !== undefined && height !== undefined ? `${width} x ${height}` : "",
    codec ?? "",
    fps !== undefined ? `${Number(fps.toFixed(2))} fps` : "",
  ].filter((part) => part.length > 0);
  return parts.length > 0 ? parts.join(", ") : ABSENT;
}

/**
 * The shape of the picture for the `video` element's box, so that the box
 * has its size before the browser has read the file: the record's, else
 * 16:9. `auto` lets the file's own shape take over once it is known.
 */
function pictureAspectRatio(clip: WorkflowClip): string {
  const { width, height } = clip.file;
  return width !== undefined && height !== undefined
    ? `auto ${width} / ${height}`
    : "auto 16 / 9";
}

/**
 * Start the clip once the browser has read its metadata. The `autoplay`
 * attribute is not used: with it one of the tested browser engines begins
 * before it has the metadata and then stops at the first frames. A browser
 * that refuses to start a clip by itself leaves it to its play control.
 */
function startClip(event: React.SyntheticEvent<HTMLVideoElement>): void {
  const started: Promise<void> | undefined = event.currentTarget.play();
  started?.catch(() => undefined);
}

function producerText(clip: WorkflowClip): string {
  const parts = [clip.producer?.name ?? "", clip.producer?.version ?? ""];
  return parts.filter((part) => part.length > 0).join(" ") || ABSENT;
}

function FacesIndicator({ clip }: { clip: WorkflowClip }): JSX.Element {
  const indicator = facesIndicator(facesMark(clip));
  return (
    <StatusIndicator type={indicator.type}>{indicator.text}</StatusIndicator>
  );
}

/**
 * Whether the device uploaded the clip, and why not when it recorded a
 * reason (Requirement 18.3). `-` for a clip the device says nothing about.
 * The state is one word and stays on one line, and the reason has a line
 * of its own under it.
 */
function CloudIndicator({ clip }: { clip: WorkflowClip }): JSX.Element {
  if (!clip.upload) {
    return <>{ABSENT}</>;
  }
  const indicator = uploadIndicator(clip.upload);
  const reason = uploadReasonText(clip.upload);
  return (
    <>
      <StatusIndicator type={indicator.type} wrapText={false}>
        {indicator.text}
      </StatusIndicator>
      {reason && (
        <Box variant="small" color="text-body-secondary" display="block">
          {reason}
        </Box>
      )}
    </>
  );
}

function Detail({
  label,
  children,
}: {
  label: string;
  children: React.ReactNode;
}): JSX.Element {
  return (
    <div>
      <Box variant="awsui-key-label">{label}</Box>
      <div>{children}</div>
    </div>
  );
}

interface ClipPlayerProps {
  registrationId: string;
  clip: WorkflowClip;
  /** The sign-in token for the media address, when sign-in is on. */
  token?: string;
  /** Whether the `video` element reported an error for this clip. */
  failed: boolean;
  /** Whether the clip is no longer in the device's list. */
  removed: boolean;
  timezoneLabel: string;
  onError: () => void;
  onClose: () => void;
}

/**
 * The player: one native `video` element that loads the clip from the
 * device with byte ranges, so the browser's own controls seek in it, and
 * the clip's details below. The clip starts, muted, when its metadata is
 * there. When a clip is chosen, the page is moved so
 * that the picture is in view. When the element reports an error, a message
 * takes its place and the download link stays.
 */
export function ClipPlayer({
  registrationId,
  clip,
  token,
  failed,
  removed,
  timezoneLabel,
  onError,
  onClose,
}: ClipPlayerProps): JSX.Element {
  const label = clipLabel(clip);
  const videoRef = React.useRef<HTMLVideoElement>(null);
  // The player opens above the table the clip was chosen in, so the picture
  // can lie outside the window. Bring it into view with the least movement.
  // Its box already has the picture's shape, so it does not grow afterwards.
  // A refresh of the list moves nothing: the effect follows the chosen clip.
  React.useEffect(() => {
    videoRef.current?.scrollIntoView?.({ block: "nearest" });
  }, [clip.clipId, failed]);
  return (
    <div data-testid="clip-player">
      <SpaceBetween size="m">
        <Header
          variant="h3"
          actions={
            <SpaceBetween direction="horizontal" size="xs">
              <Button
                iconName="download"
                href={registrationClipMediaUrl(registrationId, clip.clipId, {
                  token,
                  download: true,
                })}
                ariaLabel={`Download clip ${label}`}
              >
                Download
              </Button>
              <Button onClick={onClose} ariaLabel="Close the player">
                Close
              </Button>
            </SpaceBetween>
          }
        >
          {label}
        </Header>
        {failed ? (
          <Alert type={removed ? "info" : "error"}>
            {removed ? CLIP_REMOVED_MESSAGE : CLIP_NOT_PLAYABLE_MESSAGE}
          </Alert>
        ) : (
          <video
            key={clip.clipId}
            ref={videoRef}
            data-testid="clip-video"
            controls
            muted
            playsInline
            preload="metadata"
            onLoadedMetadata={startClip}
            src={registrationClipMediaUrl(registrationId, clip.clipId, {
              token,
            })}
            aria-label={`Clip ${label}`}
            onError={onError}
            style={{
              display: "block",
              width: "100%",
              maxHeight: "70vh",
              aspectRatio: pictureAspectRatio(clip),
              background: "#000",
              // Room for the player's heading above the picture when the
              // page is moved to it.
              scrollMarginTop: "96px",
              scrollMarginBottom: "16px",
            }}
          />
        )}
        <ColumnLayout columns={4} variant="text-grid">
          <Detail label={`Started ${timezoneLabel}`}>
            {formatStarted(clip)}
          </Detail>
          <Detail label="Length">{formatClipLength(clip.durationS)}</Detail>
          <Detail label="Kind">{clipKindName(clip.kind)}</Detail>
          <Detail label="Faces">
            <FacesIndicator clip={clip} />
          </Detail>
          <Detail label="Version">{clipVersion(clip)}</Detail>
          <Detail label="Picture">{pictureText(clip)}</Detail>
          <Detail label="Size">{formatClipBytes(clip.file.bytes)}</Detail>
          <Detail label="Flagged">{flaggedText(clip)}</Detail>
          <Detail label="Producer">{producerText(clip)}</Detail>
          {clip.upload && (
            <Detail label="Cloud">
              <CloudIndicator clip={clip} />
            </Detail>
          )}
          {(clip.attributes ?? []).map((attribute, index) => (
            <Detail key={`${index}-${attribute.label}`} label={attribute.label}>
              {attribute.value || ABSENT}
            </Detail>
          ))}
        </ColumnLayout>
      </SpaceBetween>
    </div>
  );
}

/** What the section says under its heading (Requirements 8.6, 10.3, 18.3). */
function sectionDescription(list: WorkflowClipList): string {
  const sentences = ["Clips published for this workflow on this device."];
  if (list.storage) {
    const used =
      list.storage.usedBytes === null
        ? ""
        : ` (${formatClipBytes(list.storage.usedBytes)} in use)`;
    sentences.push(
      `The device keeps up to ${formatClipBytes(list.storage.limitBytes)} of clips for all workflows and removes the oldest first${used}.`,
    );
  } else {
    sentences.push(
      "The device keeps the clips of all workflows within a bound and removes the oldest first.",
    );
  }
  if (list.total > list.clips.length) {
    sentences.push(
      `The newest ${list.clips.length} of ${list.total} clips are listed.`,
    );
  }
  sentences.push(
    "Faces shows what a clip's producer recorded. The pictures of this workflow's runs are not blurred.",
  );
  if (clipsCarryUpload(list.clips)) {
    sentences.push("Cloud shows whether this device uploaded a clip.");
  }
  return sentences.join(" ");
}

function ClipsSection({
  registrationId,
  list,
}: {
  registrationId: string;
  list: WorkflowClipList;
}): JSX.Element | null {
  const { token, authEnabled } = useAuth();
  // The token of whichever sign-in is on: the existing token sign-in, else
  // the local login's session. A `video` element cannot send a header, so
  // it goes into the media address.
  const mediaToken = authEnabled ? token : loadStoredSession()?.token;
  const [selected, setSelected] = React.useState<WorkflowClip | null>(null);
  const [failed, setFailed] = React.useState(false);
  const [kind, setKind] = React.useState<string | null>(null);
  const [faces, setFaces] = React.useState<FacesMark | null>(null);

  const clips = list.clips;
  const chosen = React.useMemo(
    () => filterClips(clips, { kind, faces }),
    [clips, kind, faces],
  );
  const {
    items,
    collectionProps,
    filterProps,
    paginationProps,
    filteredItemsCount,
  } = useCollection(chosen, {
    filtering: { filteringFunction: clipMatchesText },
    pagination: { pageSize: CLIPS_PAGE_SIZE },
    sorting: {
      defaultState: { sortingColumn: STARTED_SORTING, isDescending: true },
    },
  });

  if (clips.length === 0 && selected === null) {
    return null;
  }

  // The player keeps the clip it was given, so it still has its details
  // after a refresh no longer lists the clip.
  const listed =
    selected === null
      ? undefined
      : clips.find((clip) => clip.clipId === selected.clipId);
  const playing = listed ?? selected;
  const select = (clip: WorkflowClip): void => {
    setSelected(clip);
    setFailed(false);
  };
  const close = (): void => {
    setSelected(null);
    setFailed(false);
  };

  const timezoneLabel = format(new Date(), DATE_TZ_OFFSET);
  const filterSet =
    filterProps.filteringText.trim().length > 0 ||
    kind !== null ||
    faces !== null;
  const matching = filteredItemsCount ?? chosen.length;
  const kinds = clipKinds(clips);
  // Only while the device says something about the upload of clips, which
  // it does while the upload is configured on it.
  const showCloud = clipsCarryUpload(clips);
  const kindOptions: SelectProps.Option[] = [
    ANY_KIND,
    ...(kind !== null && !kinds.includes(kind) ? [kind] : []),
    ...kinds,
  ].map((option) =>
    typeof option === "string"
      ? { label: clipKindName(option), value: option }
      : option,
  );

  const columnDefinitions: TableProps.ColumnDefinition<WorkflowClip>[] = [
    {
      id: "started",
      header: `Started ${timezoneLabel}`,
      cell: (clip): React.ReactNode => formatStarted(clip),
      sortingField: "startTs",
    },
    {
      id: "clip",
      header: "Clip",
      cell: (clip): React.ReactNode => clipLabel(clip),
    },
    {
      id: "kind",
      header: "Kind",
      cell: (clip): React.ReactNode => clipKindName(clip.kind),
    },
    {
      id: "length",
      header: "Length",
      cell: (clip): React.ReactNode => formatClipLength(clip.durationS),
      sortingField: "durationS",
    },
    {
      id: "flagged",
      header: "Flagged",
      cell: (clip): React.ReactNode => flaggedText(clip),
    },
    {
      id: "faces",
      header: "Faces",
      cell: (clip): React.ReactNode => <FacesIndicator clip={clip} />,
      // Wide enough for "Not blurred" on one line: a status indicator
      // breaks inside a word when its column is narrower.
      minWidth: 120,
    },
    // Beside Faces: the two marks that say how a clip of people is handled.
    ...(showCloud
      ? [
          {
            id: "cloud",
            header: "Cloud",
            cell: (clip: WorkflowClip): React.ReactNode => (
              <CloudIndicator clip={clip} />
            ),
          },
        ]
      : []),
    {
      id: "version",
      header: "Version",
      cell: (clip): React.ReactNode => clipVersion(clip),
    },
    {
      id: "size",
      header: "Size",
      cell: (clip): React.ReactNode => formatClipBytes(clip.file.bytes),
      sortingComparator: bySize,
      minWidth: 95,
    },
    {
      id: "actions",
      header: "Actions",
      cell: (clip): React.ReactNode => (
        // A click on the link saves the clip and does not choose its row.
        <span
          role="presentation"
          onClick={(event): void => event.stopPropagation()}
        >
          <Link
            href={registrationClipMediaUrl(registrationId, clip.clipId, {
              token: mediaToken,
              download: true,
            })}
            ariaLabel={`Download clip ${clipLabel(clip)}`}
          >
            Download
          </Link>
        </span>
      ),
    },
  ];

  return (
    <Container
      data-testid="clips-section"
      header={
        <Header
          variant="h2"
          counter={
            filterSet ? `(${matching}/${clips.length})` : `(${clips.length})`
          }
          description={sectionDescription(list)}
        >
          Clips
        </Header>
      }
    >
      <SpaceBetween size="l">
        {playing && (
          <ClipPlayer
            registrationId={registrationId}
            clip={playing}
            token={mediaToken}
            failed={failed}
            removed={listed === undefined}
            timezoneLabel={timezoneLabel}
            onError={(): void => setFailed(true)}
            onClose={close}
          />
        )}
        <Table
          {...collectionProps}
          variant="embedded"
          wrapLines
          // The columns are wider than a small window, with the Cloud
          // column and without it. The table then scrolls sideways, and
          // the Download links stay in view.
          stickyColumns={{ last: 1 }}
          trackBy="clipId"
          selectionType="single"
          selectedItems={playing ? [playing] : []}
          onSelectionChange={({ detail }): void => {
            if (detail.selectedItems.length > 0) {
              select(detail.selectedItems[0]);
            }
          }}
          onRowClick={({ detail }): void => select(detail.item)}
          ariaLabels={{
            selectionGroupLabel: "Clip to play",
            itemSelectionLabel: (_selection, clip): string =>
              `Play ${clipLabel(clip)}`,
            tableLabel: "Clips",
          }}
          columnDefinitions={columnDefinitions}
          items={items}
          filter={
            <div
              style={{
                display: "flex",
                flexWrap: "wrap",
                gap: "8px",
                alignItems: "flex-end",
              }}
            >
              <div style={{ flex: "1 1 240px" }}>
                <TextFilter
                  {...filterProps}
                  filteringPlaceholder="Find clips"
                  filteringAriaLabel="Find clips"
                />
              </div>
              <Select
                data-testid="clips-kind-filter"
                ariaLabel="Kind of clip"
                options={kindOptions}
                selectedOption={
                  kindOptions.find((option) => option.value === kind) ??
                  ANY_KIND
                }
                onChange={({ detail }): void =>
                  setKind(detail.selectedOption.value || null)
                }
              />
              <Select
                data-testid="clips-faces-filter"
                ariaLabel="Faces mark"
                options={FACES_OPTIONS}
                selectedOption={
                  FACES_OPTIONS.find((option) => option.value === faces) ??
                  FACES_OPTIONS[0]
                }
                onChange={({ detail }): void =>
                  setFaces((detail.selectedOption.value as FacesMark) || null)
                }
              />
            </div>
          }
          pagination={
            <Pagination
              {...paginationProps}
              ariaLabels={{
                nextPageLabel: "Next page of clips",
                previousPageLabel: "Previous page of clips",
                pageLabel: (pageNumber): string =>
                  `Page ${pageNumber} of the clips`,
              }}
            />
          }
          empty={
            filterSet ? (
              <EmptyTable
                header="No clips match"
                message="No clip of this workflow matches the filter."
              />
            ) : (
              <EmptyTable
                header="No clips"
                message="This workflow has no clip on this device now."
              />
            )
          }
        />
      </SpaceBetween>
    </Container>
  );
}

/**
 * Asks the device for the clips of the registration's workflow and shows
 * the Clips section once there is at least one. It renders nothing before
 * the first answer, while the list is empty, and when the request fails
 * (a device whose LocalServer has no clip playback answers 404). A refresh
 * that fails keeps the last list.
 */
export default function ClipsPanel({
  registrationId,
}: {
  registrationId: string;
}): JSX.Element | null {
  const clipsQuery = useQuery({
    queryKey: clipsQueryKey(registrationId),
    queryFn: async () => (await listRegistrationClips(registrationId)) ?? null,
    refetchInterval: CLIPS_POLL_INTERVAL_MS,
    retry: false,
  });
  const list = clipsQuery.data;
  if (!list || !Array.isArray(list.clips)) {
    return null;
  }
  return <ClipsSection registrationId={registrationId} list={list} />;
}

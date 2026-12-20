import {
  AudioOutlined, FileOutlined, FileTextOutlined, FileZipOutlined, NodeIndexOutlined,
  PaperClipOutlined, PictureOutlined, SoundOutlined, TableOutlined, VideoCameraOutlined,
} from "@ant-design/icons";
import type { SandboxFileKind, SandboxInboxType } from "./types";

const files = {
  image: { label: "图片", icon: <PictureOutlined /> },
  vector: { label: "矢量图", icon: <NodeIndexOutlined /> },
  audio: { label: "音频", icon: <SoundOutlined /> },
  midi: { label: "MIDI", icon: <SoundOutlined /> },
  video: { label: "视频", icon: <VideoCameraOutlined /> },
  table: { label: "表格", icon: <TableOutlined /> },
  text: { label: "文本", icon: <FileTextOutlined /> },
  document: { label: "文档", icon: <FileOutlined /> },
  archive: { label: "压缩包", icon: <FileZipOutlined /> },
  other: { label: "其他", icon: <PaperClipOutlined /> },
};

export function fileKindMeta(kind: string) {
  return files[kind as SandboxFileKind] ?? files.other;
}

export const INBOX_TYPE_META = {
  image: files.image,
  file: { label: "文件", icon: files.other.icon },
  record: { label: "语音", icon: <AudioOutlined /> },
  video: files.video,
};

export const inboxOptions = (Object.keys(INBOX_TYPE_META) as SandboxInboxType[]).map((value) => ({
  value,
  label: <>{INBOX_TYPE_META[value].icon} {INBOX_TYPE_META[value].label}</>,
}));

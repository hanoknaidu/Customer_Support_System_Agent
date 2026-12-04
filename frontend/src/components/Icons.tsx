import type { SVGProps } from "react";

/** One icon family: 20px grid, 1.5px stroke, round caps and joins. */
function Icon({ children, ...props }: SVGProps<SVGSVGElement>) {
  return (
    <svg
      width="20"
      height="20"
      viewBox="0 0 20 20"
      fill="none"
      stroke="currentColor"
      strokeWidth="1.5"
      strokeLinecap="round"
      strokeLinejoin="round"
      aria-hidden="true"
      focusable="false"
      {...props}
    >
      {children}
    </svg>
  );
}

export const SidebarIcon = () => (
  <Icon>
    <rect x="2.75" y="3.75" width="14.5" height="12.5" rx="2.5" />
    <path d="M7.75 3.75v12.5" />
  </Icon>
);

export const ComposeIcon = () => (
  <Icon>
    <path d="M9.25 3.75H5.5a1.75 1.75 0 0 0-1.75 1.75v9a1.75 1.75 0 0 0 1.75 1.75h9a1.75 1.75 0 0 0 1.75-1.75v-3.75" />
    <path d="M14.6 3.4a1.45 1.45 0 0 1 2.05 2.05L10.5 11.6l-2.75.65.65-2.75 6.2-6.1Z" />
  </Icon>
);

export const ArrowUpIcon = () => (
  <Icon strokeWidth="1.75">
    <path d="M10 15.5v-11M5.5 9 10 4.5 14.5 9" />
  </Icon>
);

export const StopIcon = () => (
  <svg width="20" height="20" viewBox="0 0 20 20" aria-hidden="true" focusable="false">
    <rect x="6" y="6" width="8" height="8" rx="1.5" fill="currentColor" />
  </svg>
);

export const TrashIcon = () => (
  <Icon>
    <path d="M3.75 5.75h12.5M8 5.75V4.5c0-.41.34-.75.75-.75h2.5c.41 0 .75.34.75.75v1.25" />
    <path d="M5.25 5.75 6 15.1c.07.8.74 1.4 1.54 1.4h4.92c.8 0 1.47-.6 1.54-1.4l.75-9.35" />
  </Icon>
);

export const CopyIcon = () => (
  <Icon>
    <rect x="6.75" y="6.75" width="9.5" height="9.5" rx="2" />
    <path d="M13.25 6.75V5.5a1.75 1.75 0 0 0-1.75-1.75h-6A1.75 1.75 0 0 0 3.75 5.5v6c0 .97.78 1.75 1.75 1.75h1.25" />
  </Icon>
);

export const CheckIcon = () => (
  <Icon>
    <path d="m4.75 10.5 3.5 3.5 7-8" />
  </Icon>
);

export const RetryIcon = () => (
  <Icon>
    <path d="M15.9 10.6a6 6 0 1 1-1.6-5.05" />
    <path d="M15.25 3.5v3.25H12" />
  </Icon>
);

export const CloseIcon = () => (
  <Icon>
    <path d="m5.5 5.5 9 9M14.5 5.5l-9 9" />
  </Icon>
);

export const SignOutIcon = () => (
  <Icon>
    <path d="M8 16.25H5.25a1.5 1.5 0 0 1-1.5-1.5v-9.5a1.5 1.5 0 0 1 1.5-1.5H8" />
    <path d="m12.5 13.5 3.5-3.5-3.5-3.5M16 10H8" />
  </Icon>
);

export const ChevronDownIcon = () => (
  <Icon>
    <path d="M6 8l4 4 4-4" />
  </Icon>
);

// Icons drawn for invoiceflow. Each one is a single line path in a 24x24 box.
const PATHS = {
  back: "M20 12H4 M10 6l-6 6 6 6",
  calc: "M5 3h14v18H5z M8 6h8v3.5H8z M8.5 13.2h.1 M12 13.2h.1 M15.5 13.2h.1 M8.5 17.2h.1 M12 17.2h.1 M15.5 17.2h.1",
  chart: "M4 3v18h17 M8.5 17v-5 M13 17V7 M17.5 17v-8",
  clock: "M3 12a9 9 0 1 0 18 0a9 9 0 1 0 -18 0 M12 7v5.5l3.5 2",
  cross: "M6 6l12 12 M18 6L6 18",
  download: "M12 4v11 M8 11l4 4 4-4 M4 15v5h16v-5",
  eye: "M2.5 12C5 7.5 8.3 5.5 12 5.5s7 2 9.5 6.5c-2.5 4.5-5.8 6.5-9.5 6.5S5 16.5 2.5 12zM9 12a3 3 0 1 0 6 0a3 3 0 1 0 -6 0",
  ground: "M3 5.5h18 M3 18.5h10 M6 9h12v6H6z M9 12h6",
  inbox: "M3 13l3-8h12l3 8v6H3z M3 13h5.5c.5 2 1.8 3 3.5 3s3-1 3.5-3H21",
  minus: "M5 12h14",
  plan: "M4 6h1.5 M4 12h1.5 M4 18h1.5 M9 6h11 M9 12h11 M9 18h7",
  plus: "M5 12h14 M12 5v14",
  receipt: "M5 3h14v18l-2.3-1.8L14.3 21 12 19.2 9.7 21l-2.4-1.8L5 21z M8.5 8h7 M8.5 11.5h7 M12.5 15h3",
  reopen: "M4 9h10a5.5 5.5 0 0 1 0 11H8 M8 4.5L3.5 9 8 13.5",
  retry: "M20 12a8 8 0 1 1-2.5-5.8 M18 2.5v4h-4",
  stamp: "M9 3h6l-1.5 7H17l2 5H5l2-5h3.5z M5 19.5h14",
} as const;

export type IconName = keyof typeof PATHS;
export const LOGO = new URL("./logo.svg", import.meta.url).href;

export function Icon({ name, className = "size-4" }: { name: IconName; className?: string }) {
  return (
    <svg viewBox="0 0 24 24" className={`inline-block shrink-0 ${className}`} fill="none" stroke="currentColor" strokeWidth={1.8} strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
      <path d={PATHS[name]} />
    </svg>
  );
}

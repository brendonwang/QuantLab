import type { ReactNode } from "react";

export default function SectionHeading({ index, title, titleId, id, aside }: { index: string; title: string; titleId?: string; id?: string; aside: ReactNode }) {
  return <div className="section-title" id={id}><div><span className="section-index">{index}</span><h2 id={titleId}>{title}</h2></div>{aside}</div>;
}

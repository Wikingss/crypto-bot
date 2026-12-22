import { Component, type ReactNode } from "react";

/** Keeps a mistake in one part of the panel from taking the rest of it away. */
export class Guard extends Component<{ children: ReactNode }, { broken: boolean }> {
  override state = { broken: false };

  static getDerivedStateFromError() {
    return { broken: true };
  }

  override render() {
    if (!this.state.broken) return this.props.children;
    return (
      <p className="failure">
        Tej części panelu nie da się pokazać. Handel działa niezależnie od niej.{" "}
        <button type="button" onClick={() => location.reload()}>
          Wczytaj panel ponownie
        </button>
      </p>
    );
  }
}

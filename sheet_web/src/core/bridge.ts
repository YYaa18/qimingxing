import type { IncomingBridgeMessage, OutgoingBridgeMessage } from "../types";

declare global {
  interface Window {
    webkit?: {
      messageHandlers?: {
        qmxSheet?: {
          postMessage: (message: unknown) => void;
        };
      };
    };
    QMXSheet?: {
      receive: (message: IncomingBridgeMessage) => void;
    };
  }
}

export type BridgeMessageHandler = (message: IncomingBridgeMessage) => void;

/**
 * Encapsulates WKWebView message transport so engines and UI controllers
 * remain decoupled from global `window.webkit` / `window.QMXSheet` wiring.
 */
export class SheetHostBridge {
  readonly hostAvailable: boolean;
  private readonly handlers = new Set<BridgeMessageHandler>();

  constructor() {
    this.hostAvailable = Boolean(window.webkit?.messageHandlers?.qmxSheet);
  }

  install(): void {
    window.QMXSheet = {
      receive: (message: IncomingBridgeMessage) => {
        for (const handler of this.handlers) {
          handler(message);
        }
      },
    };
  }

  onMessage(handler: BridgeMessageHandler): () => void {
    this.handlers.add(handler);
    return () => {
      this.handlers.delete(handler);
    };
  }

  post(message: OutgoingBridgeMessage | Record<string, unknown>): void {
    window.webkit?.messageHandlers?.qmxSheet?.postMessage(message);
  }
}

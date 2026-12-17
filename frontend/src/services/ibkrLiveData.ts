/** Market-data stream is intentionally unavailable pending a reviewed broker implementation. */

export interface LiveQuote {
  ticker: string;
  lastPrice: number;
  bid: number;
  ask: number;
  bidSize: number;
  askSize: number;
  timestamp: number;
}

export interface ChainUpdate {
  ticker: string;
  shortStrike: number;
  longStrike: number;
  optionType: string;
  credit: number;
  iv: number;
  delta: number;
  gamma: number;
  theta: number;
  vega: number;
  timestamp: number;
}

type Callback = (data: LiveQuote | ChainUpdate) => void;

class IBKRLiveDataService {
  // Preserve the scan hooks' interface but never initiate a socket, retry,
  // deliver synthetic quotes, or trust a stale backend during a rollout.
  async connect(): Promise<boolean> {
    return false;
  }

  subscribe(_key: string, _callback: Callback): () => void {
    return () => {};
  }

  disconnect(): void {}

  isConnected(): boolean {
    return false;
  }
}

export const ibkrLiveData = new IBKRLiveDataService();

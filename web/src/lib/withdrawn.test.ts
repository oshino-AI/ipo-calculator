import { describe, expect, it } from "vitest";
import type { IpoData, SubRecord } from "../types";
import { normalizeData, withdrawnRecords } from "./store";

const data: IpoData = {
  updatedAt: "2026-12-10T10:00+09:00",
  warnings: [],
  ipos: [
    { no: 1, name: "상장한 종목", listDate: "2026-12-01", open: 12000 },
    { no: 2, name: "철회 종목", listDate: "2026-12-02", withdrawn: true },
  ],
};

const record = (id: string, ipoNo: number): SubRecord => ({ id, ipoNo, broker: "KB증권", qty: 1, sellPrice: null });

describe("철회 종목", () => {
  it("앱 데이터에서 빠지고 번호만 남는다", () => {
    const d = normalizeData(data);
    expect(d.ipos.map((i) => i.no)).toEqual([1]);
    expect(d.withdrawnNos).toEqual([2]);
  });

  it("철회 종목의 청약 기록만 지울 대상이 된다", () => {
    const records = [record("a", 1), record("b", 2), record("c", 2)];
    expect(withdrawnRecords(records, [2]).map((r) => r.id)).toEqual(["b", "c"]);
    expect(withdrawnRecords(records, [])).toEqual([]);
    expect(withdrawnRecords(records, undefined)).toEqual([]);
  });
});

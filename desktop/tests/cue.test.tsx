import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { act, cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { LiveCue } from "../src/components/LiveCue";
import { clearCue, prepareCue, readCue, subscribeCue, type CueCard, type CueSnapshot } from "../src/lib/cue";
vi.mock("../src/lib/cue", () => ({ clearCue: vi.fn(), prepareCue: vi.fn(), subscribeCue: vi.fn(), readCue: vi.fn() }));
const card = (id: number): CueCard => ({ id, question: `Question ${id}?`, status: "ready", answer: `I tested approach ${id}.\n\nI checked the result.`, grounding: "document_supported", sourceCount: 1, error: null });
const snapshot = (cards: CueCard[] = []): CueSnapshot => ({ sessionId: 1, cards, notice: null });
let updateCue: (snapshot: import("../src/lib/cue").CueSnapshot) => void = () => {};
const pushCue = (snapshot: import("../src/lib/cue").CueSnapshot) => act(() => updateCue(snapshot));
beforeEach(() => { vi.resetAllMocks(); vi.mocked(subscribeCue).mockImplementation(async callback => { updateCue = callback; return () => {}; }); vi.mocked(readCue).mockResolvedValue(snapshot()); vi.mocked(clearCue).mockResolvedValue(); vi.mocked(prepareCue).mockResolvedValue(); });
afterEach(cleanup);
it("renders chronological ready-to-speak cards without requiring Clear between questions", async () => {
  vi.mocked(readCue).mockResolvedValue(snapshot([card(1), card(2), card(3)]));
  render(<LiveCue sessionId={1} active />);
  await screen.findByText("I tested approach 3.");
  expect(screen.getAllByRole("article").map(node => node.getAttribute("aria-label"))).toEqual(["Cue 1", "Cue 2", "Cue 3"]);
  expect(screen.getAllByText("Uses 1 document excerpt")).toHaveLength(3);
  expect(prepareCue).not.toHaveBeenCalled();
});
it("retains every card without count pruning", async () => {
  vi.mocked(readCue).mockResolvedValue(snapshot(Array.from({ length: 40 }, (_, index) => card(index + 1))));
  render(<LiveCue sessionId={1} active />);
  await screen.findByText("I tested approach 40."); expect(screen.getAllByRole("article")).toHaveLength(40);
});
it("Remove deletes only the selected card and later cards continue arriving", async () => {
  vi.mocked(readCue).mockResolvedValue(snapshot([card(1), card(2), card(3)]));
  render(<LiveCue sessionId={1} active />); await screen.findByText("I tested approach 2.");
  fireEvent.click(screen.getByRole("button", { name: "Remove cue 2" }));
  await waitFor(() => expect(screen.queryByText("I tested approach 2.")).toBeNull());
  expect(clearCue).toHaveBeenCalledWith(1, 2); expect(screen.getByText("I tested approach 1.")).toBeTruthy(); expect(screen.getByText("I tested approach 3.")).toBeTruthy();
  pushCue(snapshot([card(1), card(3), card(4)]));
  await screen.findByText("I tested approach 4."); expect(screen.getAllByRole("article")).toHaveLength(3);
});
it("shows generating and queued questions independently while retaining completed cards", async () => {
  vi.mocked(readCue).mockResolvedValue(snapshot([card(1), { ...card(2), status: "generating", answer: null }, { ...card(3), status: "queued", answer: null }]));
  render(<LiveCue sessionId={1} active />); await screen.findByText("Queued");
  expect(screen.getByText("I tested approach 1.")).toBeTruthy(); expect(screen.getAllByText("Preparing answer…").length).toBeGreaterThan(0);
  expect(screen.queryByRole("button", { name: "Remove cue 2" })).toBeNull();
});
it("a failed answer can retry without removing other cues", async () => {
  vi.mocked(readCue).mockResolvedValue(snapshot([card(1), { ...card(2), status: "failed", answer: null, error: "Mock provider unavailable" }]));
  render(<LiveCue sessionId={1} active />); await screen.findByRole("alert");
  fireEvent.click(screen.getByRole("button", { name: "Retry answer" }));
  await waitFor(() => expect(prepareCue).toHaveBeenCalledWith(1, 2, true)); expect(screen.getByText("I tested approach 1.")).toBeTruthy();
});
it("clears the feed on stop/logout and does not restore cards on restart", async () => {
  vi.mocked(readCue).mockResolvedValue(snapshot([card(1)]));
  const { rerender } = render(<LiveCue sessionId={1} active />); await screen.findByText("I tested approach 1.");
  rerender(<LiveCue sessionId={1} active={false} />); expect(screen.queryByLabelText("Live Cue feed")).toBeNull();
  vi.mocked(readCue).mockResolvedValue({ sessionId: 2, cards: [], notice: null });
  rerender(<LiveCue sessionId={2} active />); expect(screen.queryByText("I tested approach 1.")).toBeNull(); await screen.findByText("Checking transcription connection…");
});
it("a stale initial snapshot from the previous session cannot restore cue answers", async () => {
  let finish!: (value: CueSnapshot) => void;
  vi.mocked(readCue).mockImplementationOnce(() => new Promise(resolve => { finish = resolve; }));
  const { rerender } = render(<LiveCue sessionId={1} active />); await waitFor(() => expect(readCue).toHaveBeenCalled());
  rerender(<LiveCue sessionId={1} active={false} />); finish(snapshot([card(1)]));
  await waitFor(() => expect(screen.queryByText("I tested approach 1.")).toBeNull());
});
it("intent fallback notice does not hide the completed feed", async () => {
  vi.mocked(readCue).mockResolvedValue({ ...snapshot([card(1)]), notice: "Local question detection remains active." });
  render(<LiveCue sessionId={1} active />); await screen.findByText("Local question detection remains active."); expect(screen.getByText("I tested approach 1.")).toBeTruthy();
});
it("does not yank a reader away from older cards when a new cue arrives", async () => {
  vi.mocked(readCue).mockResolvedValue(snapshot([card(1)]));
  render(<LiveCue sessionId={1} active />); await screen.findByText("I tested approach 1.");
  const scroller = screen.getByLabelText("Session cue cards");
  Object.defineProperty(scroller, "scrollHeight", { configurable: true, value: 1000 }); Object.defineProperty(scroller, "clientHeight", { configurable: true, value: 200 }); scroller.scrollTop = 0; fireEvent.scroll(scroller);
  pushCue(snapshot([card(1), card(2)]));
  await screen.findByText("I tested approach 2."); expect(scroller.scrollTop).toBe(0);
  fireEvent.click(await screen.findByRole("button", { name: "New cue · View latest" })); expect(scroller.scrollTop).toBe(1000);
});

it("a late Remove completion cannot hide a card in a fresh session", async () => {
  let finish!: () => void;
  vi.mocked(clearCue).mockImplementationOnce(() => new Promise(resolve => { finish = resolve; }));
  vi.mocked(readCue).mockResolvedValue(snapshot([card(1)]));
  const { rerender } = render(<LiveCue sessionId={1} active />); await screen.findByText("I tested approach 1.");
  fireEvent.click(screen.getByRole("button", { name: "Remove cue 1" }));
  vi.mocked(readCue).mockResolvedValue({ sessionId: 2, notice: null, cards: [{ ...card(1), answer: "I am answering the fresh session question." }] });
  rerender(<LiveCue sessionId={2} active />); await screen.findByText("I am answering the fresh session question.");
  finish(); await waitFor(() => expect(screen.getByText("I am answering the fresh session question.")).toBeTruthy());
});
it("an existing completed answer remains readable during its related update", async () => {
  vi.mocked(readCue).mockResolvedValue(snapshot([{ ...card(1), status: "generating" }]));
  render(<LiveCue sessionId={1} active />); await screen.findByText("I tested approach 1.");
  expect(screen.getByRole("button", { name: "Remove cue 1" })).toBeTruthy();
});

it("logs only correlation and UI observation timing without private cue content", async () => {
  const info = vi.spyOn(console, "info").mockImplementation(() => {});
  try {
    vi.mocked(readCue).mockResolvedValue(snapshot([{ ...card(1), questionId: "q-ui-test", readyAtUnixMs: Date.now() - 20 }]));
    render(<LiveCue sessionId={1} active />);
    await screen.findByText("I tested approach 1.");
    await waitFor(() => expect(info).toHaveBeenCalled());
    const record = JSON.parse(info.mock.calls[0][1] as string);
    expect(record.stage).toBe("cue_ui_observed");
    expect(record.question_id).toBe("q-ui-test");
    expect(record.native_ready_to_ui_observed_ms).toBeGreaterThanOrEqual(0);
    expect(JSON.stringify(info.mock.calls)).not.toContain("I tested approach");
    expect(JSON.stringify(info.mock.calls)).not.toContain("Question 1");
  } finally { info.mockRestore(); }
});

it("updates the same card from responding draft to validated ready text using push", async () => {
 vi.mocked(readCue).mockResolvedValue(snapshot([{...card(1),status:"generating",answer:null}]));
 render(<LiveCue sessionId={1} active/>);await screen.findByText("Question 1?");
 pushCue(snapshot([{...card(1),status:"responding",grounding:null,answer:"I would clarify the goal."}]));
 expect(screen.getByText("Responding")).toBeTruthy();expect(screen.getByText("Draft · final grounding checks pending")).toBeTruthy();
 expect(screen.queryByText("Ready to speak")).toBeNull();expect(screen.getAllByRole("article")).toHaveLength(1);
 pushCue(snapshot([{...card(1),status:"responding",answer:"I would clarify the goal. Then test the plan."}]));
 expect(screen.getAllByRole("article")).toHaveLength(1);
 pushCue(snapshot([card(1)]));expect(screen.getByText("Ready to speak")).toBeTruthy();
 expect(screen.queryByText("Draft · final grounding checks pending")).toBeNull();
 expect(readCue).toHaveBeenCalledTimes(1);
});
it("clears a rejected partial, retries cleanly and can Remove while responding", async () => {
 vi.mocked(readCue).mockResolvedValue(snapshot([{...card(1),status:"responding",grounding:null,answer:"I would clarify the goal."},card(2)]));
 render(<LiveCue sessionId={1} active/>);await screen.findByText("I would clarify the goal.");
 pushCue(snapshot([{...card(1),status:"failed",answer:null,error:"Unable to prepare an answer."},card(2)]));
 expect(screen.queryByText("I would clarify the goal.")).toBeNull();fireEvent.click(screen.getByText("Retry answer"));
 await waitFor(()=>expect(prepareCue).toHaveBeenCalledWith(1,1,true));
 pushCue(snapshot([{...card(1),status:"responding",answer:"I would check a new plan."},card(2)]));
 fireEvent.click(screen.getByRole("button",{name:"Remove cue 1"}));await waitFor(()=>expect(screen.queryByText("I would check a new plan.")).toBeNull());
 expect(screen.getByText("I tested approach 2.")).toBeTruthy();
});

it("logs first visible draft timing per attempt without answer text and unsubscribes on cleanup",async()=>{
 const info=vi.spyOn(console,"info").mockImplementation(()=>{});const unlisten=vi.fn();
 vi.mocked(subscribeCue).mockImplementation(async callback=>{updateCue=callback;return unlisten;});
 vi.mocked(readCue).mockResolvedValue(snapshot([{...card(1),status:"responding",attempt:2,questionId:"q-first-output",firstOutputAtUnixMs:Date.now()-15,grounding:null,answer:"Private draft sentence."}]));
 try {
  const view=render(<LiveCue sessionId={1} active/>);await screen.findByText("Private draft sentence.");
  await waitFor(()=>expect(info).toHaveBeenCalled());
  const record=JSON.parse(info.mock.calls[0][1] as string);
  expect(record.stage).toBe("cue_first_output_ui_observed");expect(record.attempt).toBe(2);expect(record.native_first_output_to_ui_observed_ms).toBeGreaterThanOrEqual(0);
  expect(JSON.stringify(info.mock.calls)).not.toContain("Private draft sentence.");
  view.unmount();expect(unlisten).toHaveBeenCalledOnce();
 } finally {info.mockRestore();}
});

const codeValue = { language: "Python", approach: "Track seen values.", code: "def duplicates(values):\n    seen = set()\n    return seen\n", complexity: "O(n) time and O(n) space.", what_to_say: "I track values in a set." };
it("renders Code Assist sections with exact code formatting and normal cards unchanged", async () => {
  vi.mocked(readCue).mockResolvedValue(snapshot([{ ...card(1), cueKind: "code", codeAssist: codeValue, answer: codeValue.what_to_say }, card(2)]));
  const { container } = render(<LiveCue sessionId={1} active />);
  await screen.findByText("Code Assist");
  expect(container.querySelector("pre code")?.textContent).toBe(codeValue.code);
  for (const label of ["Approach", "Code", "Complexity", "What to say", "Question", "Ready to speak"]) expect(screen.getByText(label)).toBeTruthy();
  expect(container.querySelector("script")).toBeNull();
});
it("updates one code draft through Responding to Ready with optional complexity", async () => {
  vi.mocked(readCue).mockResolvedValue(snapshot([{ ...card(1), cueKind: "code", codeAssist: { ...codeValue, complexity: null }, status: "responding" }]));
  render(<LiveCue sessionId={1} active />);
  await screen.findByText("Draft · final grounding checks pending");
  expect(screen.getAllByRole("article")).toHaveLength(1);
  expect(screen.queryByText("Complexity")).toBeNull();
  pushCue(snapshot([{ ...card(1), cueKind: "code", codeAssist: { ...codeValue, complexity: null } }]));
  await screen.findByText("Ready");
  expect(screen.getAllByRole("article")).toHaveLength(1);
});
it("removes only the selected Code Assist card and retries a failed code request", async () => {
  vi.mocked(readCue).mockResolvedValue(snapshot([{ ...card(1), cueKind: "code", codeAssist: codeValue }, { ...card(2), cueKind: "code", status: "failed", answer: null, error: "Unavailable" }]));
  render(<LiveCue sessionId={1} active />);
  await screen.findAllByText("Code Assist");
  await screen.findByRole("button", { name: "Remove cue 1" });
  fireEvent.click(screen.getByRole("button", { name: "Remove cue 1" }));
  await waitFor(() => expect(screen.queryByRole("button", { name: "Remove cue 1" })).toBeNull());
  expect(screen.getAllByRole("article")).toHaveLength(1);
  fireEvent.click(screen.getByRole("button", { name: "Retry answer" }));
  await waitFor(() => expect(prepareCue).toHaveBeenCalledWith(1, 2, true));
});


it("emphasizes the active cue without reordering retained or queued questions", async () => {
  vi.mocked(readCue).mockResolvedValue(snapshot([card(1), { ...card(2), status: "responding", answer: "I am working through the response." }, { ...card(3), status: "queued", answer: null }]));
  render(<LiveCue sessionId={1} active />);
  await screen.findByText("I am working through the response.");
  expect(screen.getByLabelText("Cue 2").getAttribute("data-current")).toBe("true");
  expect(screen.getByLabelText("Cue 3").getAttribute("data-current")).toBe("false");
  expect(screen.getAllByRole("article").map(node => node.getAttribute("aria-label"))).toEqual(["Cue 1", "Cue 2", "Cue 3"]);
  expect(screen.getByText("Draft · final grounding checks pending")).toBeTruthy();
  pushCue(snapshot([card(1), card(2), card(3)]));
  await screen.findByText("I tested approach 3.");
  expect(screen.getByLabelText("Cue 3").getAttribute("data-current")).toBe("true");
  expect(screen.getByLabelText("Cue 2").getAttribute("data-current")).toBe("false");
});

it("describes degraded understanding without provider terminology and retains usable cues", async () => {
  vi.mocked(readCue).mockResolvedValue({ ...snapshot([card(1)]), notice: "Semantic understanding is unavailable. Local question detection remains active." });
  render(<LiveCue sessionId={1} active />);
  await screen.findByText("Conversation understanding is limited. Local question detection remains available.");
  expect(screen.getByText("I tested approach 1.")).toBeTruthy();
  expect(screen.queryByText(/Semantic understanding/)).toBeNull();
});


it("explains which speaker can trigger a cue while the active feed is empty", async () => {
  render(<LiveCue sessionId={1} active />);
  await screen.findByText("Live Cues respond to Them from System Audio. Your microphone adds context as You.");
  expect(prepareCue).not.toHaveBeenCalled();
});


it("shows source question exactly and renders the concise opening with semantic talking points", async () => {
  const original = "A customer wants to modernize their CRM, integrate it with existing enterprise systems, and improve security while keeping costs manageable. As a presales solution architect, how would you approach this requirement?";
  vi.mocked(readCue).mockResolvedValue(snapshot([{...card(1),question:original, answer:"I'd clarify the business outcome before recommending a platform.\n\n• I'd map the integration interfaces and data ownership.\n• I'd compare cost, security and operational trade-offs.\n• I'd validate the preferred option in a small pilot."}]));
  render(<LiveCue sessionId={1} active />);
  await screen.findByText(original, {exact:true});
  expect(screen.getAllByRole("listitem")).toHaveLength(3);
  expect(screen.getByText("I'd clarify the business outcome before recommending a platform.")).toBeTruthy();
  expect(screen.getByText("Ready to speak")).toBeTruthy();
});

it("labels assembled source and clears an incomplete draft on failure", async () => {
  const unfinished = "I would assess the customer's";
  vi.mocked(readCue).mockResolvedValue(snapshot([{...card(1),sourceAssembled:true,status:"responding",answer:unfinished}]));
  render(<LiveCue sessionId={1} active />);
  await screen.findByText("Assembled from finalized interviewer segments");
  expect(screen.getByText("Draft · final grounding checks pending")).toBeTruthy();
  expect(screen.getByText(unfinished)).toBeTruthy();
  expect(screen.queryByText("Ready to speak")).toBeNull();
  pushCue(snapshot([{...card(1),status:"failed",answer:null,error:"Answer incomplete. Please retry."}]));
  await screen.findByRole("button", {name:"Retry answer"});
  expect(screen.queryByText(unfinished)).toBeNull();
});


it("keeps legacy cue text readable without exposing obsolete mode labels", async () => {
  vi.mocked(readCue).mockResolvedValue(snapshot([card(1),{...card(2),assistanceMode:"glance",answer:"I'd clarify the outcome and constraints before comparing the available options.\n\n• Map the interfaces and ownership.\n• Compare security, cost and support.\n• Validate the design through a pilot."}]));
  render(<LiveCue sessionId={1} active />);
  await screen.findByText("I tested approach 1.");
  expect(screen.queryByText("Glance Mode")).toBeNull();
  expect(screen.getAllByRole("listitem")).toHaveLength(3);
  expect(screen.getByLabelText("Cue 2").getAttribute("data-assistance-mode")).toBeNull();
  expect(screen.getByLabelText("Cue 1").getAttribute("data-assistance-mode")).toBeNull();
  expect(screen.getByText("I tested approach 1.")).toBeTruthy();
});


it("does not render legacy memory cues and still removes the selected card", async () => {
  const reminder = "Challenge: Recall the actual issue and your response.";
  vi.mocked(readCue).mockResolvedValue(snapshot([{ ...card(1), memoryCues: [reminder] }, card(2)]));
  render(<LiveCue sessionId={1} active />);
  await screen.findByText("I tested approach 1.");
  expect(screen.queryByText(reminder)).toBeNull();
  expect(screen.queryByText("For you · not spoken")).toBeNull();
  fireEvent.click(screen.getByRole("button", { name: "Remove cue 1" }));
  await waitFor(() => expect(screen.queryByText(reminder)).toBeNull());
  expect(screen.getByText("I tested approach 2.")).toBeTruthy();
});

it("never presents stale memory cues during provisional output or failed retry", async () => {
  const reminder = "Result: Recall a documented outcome.";
  vi.mocked(readCue).mockResolvedValue(snapshot([{ ...card(1), status: "responding", memoryCues: [reminder] }]));
  render(<LiveCue sessionId={1} active />);
  await screen.findByText("Draft · final grounding checks pending");
  expect(screen.queryByText(reminder)).toBeNull();
  pushCue(snapshot([{ ...card(1), status: "failed", answer: null, memoryCues: [], error: "Please retry." }]));
  fireEvent.click(await screen.findByRole("button", { name: "Retry answer" }));
  await waitFor(() => expect(prepareCue).toHaveBeenCalledWith(1, 1, true));
  expect(screen.queryByText(reminder)).toBeNull();
});


it("streaming completion keeps one answer card without a memory region", async () => {
  const reminder = "Challenge: Recall the actual issue, if any.";
  vi.mocked(readCue).mockResolvedValue(snapshot([{ ...card(1), status: "responding", answer: "I connected the two systems." }]));
  render(<LiveCue sessionId={1} active />);
  await screen.findByText("I connected the two systems.");
  expect(screen.queryByRole("complementary", { name: "Memory cues, not spoken answer" })).toBeNull();
  pushCue(snapshot([{ ...card(1), answer: "I connected the two systems.", memoryCues: [reminder] }]));
  await screen.findByText("Ready to speak");
  expect(screen.queryByText(reminder)).toBeNull();
  expect(screen.getAllByRole("article")).toHaveLength(1);
  expect(screen.queryByRole("complementary", { name: "Memory cues, not spoken answer" })).toBeNull();
  expect(screen.getAllByText("I connected the two systems.")).toHaveLength(1);
  expect(screen.queryByText(reminder)).toBeNull();
  expect(document.querySelector(".live-cue-answer")?.textContent).not.toContain(reminder);
});


it("paragraph-only interview Detailed renders prose without Memory Cues", async () => {
  const answer = "I built the integration to align lead information.\n\nI tested the mappings with colleagues.";
  vi.mocked(readCue).mockResolvedValue(snapshot([{ ...card(1), assistanceMode: "detailed", paragraphOnly: true, answer, memoryCues: ["Challenge: Recall the actual issue."] }]));
  render(<LiveCue sessionId={1} active />);
  await screen.findByText("I built the integration to align lead information.");
  const spoken = document.querySelector(".live-cue-answer")!;
  expect(spoken.querySelectorAll("p")).toHaveLength(2);
  expect(spoken.querySelectorAll("ul, ol, h1, h2, h3, h4")).toHaveLength(0);
  expect(screen.queryByText("For you · not spoken")).toBeNull();
  expect(screen.queryByText("Challenge: Recall the actual issue.")).toBeNull();
  fireEvent.click(screen.getByRole("button", { name: "Remove cue 1" }));
  await waitFor(() => expect(screen.queryByText("I built the integration to align lead information.")).toBeNull());
});

it("legacy lists remain readable without obsolete mode or Memory Cue presentation", async () => {
  const answer = "I connected the systems.\n\n• I mapped the fields.\n• I checked the values.\n• I tested the exchange.";
  vi.mocked(readCue).mockResolvedValue(snapshot([{ ...card(1), assistanceMode: "glance", paragraphOnly: false, answer, memoryCues: ["Challenge: Recall the actual issue."] }, { ...card(2), assistanceMode: "detailed", paragraphOnly: false, answer }]));
  render(<LiveCue sessionId={1} active />);
  await screen.findAllByText("I connected the systems.");
  expect(screen.queryByText("For you · not spoken")).toBeNull();
  expect(document.querySelectorAll(".cue-talking-points")).toHaveLength(2);
  expect(screen.queryByText("Challenge: Recall the actual issue.")).toBeNull();
});

it("paragraph-only streamed completion retains one prose answer and no coaching section", async () => {
  const answer = "I connected the systems to align lead information.";
  vi.mocked(readCue).mockResolvedValue(snapshot([{ ...card(1), status: "responding", answer }]));
  render(<LiveCue sessionId={1} active />);
  await screen.findByText(answer);
  pushCue(snapshot([{ ...card(1), status: "ready", answer, paragraphOnly: true, memoryCues: [] }]));
  await screen.findByText("Ready to speak");
  expect(screen.getAllByText(answer)).toHaveLength(1);
  expect(document.querySelectorAll(".live-cue-answer p")).toHaveLength(1);
  expect(document.querySelectorAll(".cue-talking-points, .cue-memory")).toHaveLength(0);
});


it("a silent completion removes only the pending cue without an error or stopping the feed", async () => {
  vi.mocked(readCue).mockResolvedValue(snapshot([card(1), {...card(2),status:"generating",answer:null}]));
  render(<LiveCue sessionId={1} active />);
  await screen.findByText("Question 2?");
  pushCue(snapshot([card(1)]));
  expect(screen.queryByText("Question 2?")).toBeNull();
  expect(screen.getByText("I tested approach 1.")).toBeTruthy();
  expect(screen.queryByRole("alert")).toBeNull();
  pushCue(snapshot([card(1),card(3)]));
  await screen.findByText("I tested approach 3.");
});

it("shows silent completion separately from interrupted transcription and clears it for new work", async () => {
  vi.mocked(readCue).mockResolvedValue({ ...snapshot(), lastOutcome: "silent" });
  render(<LiveCue sessionId={1} active transcriptionStatus="Transcription interrupted" />);
  await screen.findByText("No spoken answer for the last question.");
  expect(screen.getByText("Transcription interrupted")).toBeTruthy();
  expect(screen.queryByText("Listening for the next question.")).toBeNull();
  pushCue({ ...snapshot([card(2)]), lastOutcome: null });
  await screen.findByText("I tested approach 2.");
  expect(screen.queryByText("No spoken answer for the last question.")).toBeNull();
});

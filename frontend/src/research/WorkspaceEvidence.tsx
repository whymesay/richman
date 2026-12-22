import { useEffect, useRef } from 'react';
import { useLocation, useNavigate } from 'react-router';
import { StatePanel } from '../shared/states';
import type { Evidence } from './contract';
import { EvidenceRow, type EvidenceLinkFor } from './ui';

export function useWorkspaceEvidence(result: { id: string; evidence: Evidence[] }, task = false) {
  const location = useLocation();
  const navigate = useNavigate();
  const drawer = useRef<HTMLDialogElement>(null);
  const drawerBody = useRef<HTMLDivElement>(null);
  const closeButton = useRef<HTMLButtonElement>(null);
  const evidenceId = new URLSearchParams(location.hash.slice(1)).get('evidence');
  const selected = evidenceId === null ? undefined : result.evidence.find(({ id }) => id === evidenceId);
  const openedFromAnswer = location.state?.workspaceEvidence === result.id;
  const evidenceLink: EvidenceLinkFor = (id) => ({
    to: { search: location.search, hash: `#evidence=${encodeURIComponent(id)}` },
    replace: evidenceId !== null, preventScrollReset: true,
    state: { workspaceEvidence: evidenceId === null || openedFromAnswer ? result.id : null },
  });

  useEffect(() => {
    const panel = drawer.current;
    if (!panel) return;
    if (evidenceId === null) {
      panel.close();
      return;
    }
    if (!panel.open) panel.showModal();
    drawerBody.current?.scrollTo(0, 0);
    closeButton.current?.focus();
  }, [evidenceId]);

  function closeEvidence() {
    if (openedFromAnswer) void navigate(-1);
    else void navigate({ search: location.search }, { replace: true, preventScrollReset: true });
  }

  const dialog = (
    <dialog ref={drawer} className="ui-dialog" data-placement="end" aria-labelledby="workspace-evidence-title"
      onCancel={(event) => { event.preventDefault(); closeEvidence(); }}>
      <header className="ui-dialog-head">
        <h2 id="workspace-evidence-title">引用证据</h2>
        <button ref={closeButton} className="secondary-button" type="button" onClick={closeEvidence}>返回问答</button>
      </header>
      <div className="ui-dialog-body" ref={drawerBody}>
        {selected ? <ul className="research-list"><EvidenceRow embedded={task} item={selected} evidence={result.evidence} evidenceLink={evidenceLink} /></ul>
          : <StatePanel layout="compact" kind="missing" title="找不到本次问答的证据" />}
      </div>
    </dialog>
  );
  return { evidenceLink, dialog };
}

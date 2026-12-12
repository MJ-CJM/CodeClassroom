<script setup lang="ts">
import { onBeforeUnmount, onMounted, ref, watch } from 'vue';
import * as monaco from 'monaco-editor/esm/vs/editor/editor.api';
import 'monaco-editor/esm/vs/basic-languages/java/java.contribution';
import EditorWorker from 'monaco-editor/esm/vs/editor/editor.worker?worker';
import { nodePath, type Diagnostic, type WorkspaceNode } from '../composables/workspaceTypes';

self.MonacoEnvironment = { getWorker: () => new EditorWorker() };
const props = defineProps<{ projectId: string; nodes: WorkspaceNode[]; selected: string | null; readonly: boolean; diagnostics: Diagnostic[] }>();
const emit = defineEmits<{ change: [id: string, content: string] }>();
const host = ref<HTMLElement>();
let editor: monaco.editor.IStandaloneCodeEditor | undefined;
let snippets: monaco.IDisposable | undefined;
const models = new Map<string, monaco.editor.ITextModel>();
const viewStates = new Map<string, monaco.editor.ICodeEditorViewState>();
let currentId: string | null = null; let externalUpdate = false;

function refresh() {
  if (!editor) return;
  for (const [id, model] of models) if (!props.nodes.some(n => n.id === id && n.kind === 'file')) { model.dispose(); models.delete(id); viewStates.delete(id); }
  for (const node of props.nodes.filter(n => n.kind === 'file')) {
    let model = models.get(node.id);
    if (!model) {
      const path = nodePath(node, props.nodes);
      model = monaco.editor.createModel(node.content ?? '', path.endsWith('.java') ? 'java' : 'plaintext',
        monaco.Uri.parse(`inmemory://${encodeURIComponent(props.projectId)}/${encodeURIComponent(node.id)}/${path}`));
      const id = node.id;
      model.onDidChangeContent(() => { if (!externalUpdate && !props.readonly) emit('change', id, model!.getValue()); });
      models.set(node.id, model);
    } else if (model.getValue() !== (node.content ?? '')) {
      externalUpdate = true;
      model.pushEditOperations([], [{ range: model.getFullModelRange(), text: node.content ?? '' }], () => null);
      externalUpdate = false;
    }
    monaco.editor.setModelLanguage(model, node.name.endsWith('.java') ? 'java' : 'plaintext');
    const path = nodePath(node, props.nodes);
    monaco.editor.setModelMarkers(model, 'last-compile', props.diagnostics.filter(d => d.path === path).map(d => ({
      severity: monaco.MarkerSeverity.Error, startLineNumber: d.line, endLineNumber: d.line,
      startColumn: 1, endColumn: 1, message: d.message,
    })));
  }
  if (currentId !== props.selected) {
    if (currentId) { const state = editor.saveViewState(); if (state) viewStates.set(currentId, state); }
    currentId = props.selected;
    editor.setModel(currentId ? models.get(currentId) ?? null : null);
    const state = currentId ? viewStates.get(currentId) : null; if (state) editor.restoreViewState(state);
  } else if (currentId && editor.getModel() !== models.get(currentId)) editor.setModel(models.get(currentId) ?? null);
  editor.updateOptions({ readOnly: props.readonly });
}
function reveal(line: number) { editor?.setPosition({ lineNumber: line, column: 1 }); editor?.revealLineInCenter(line); editor?.focus(); }
defineExpose({ reveal });
onMounted(() => {
  snippets = monaco.languages.registerCompletionItemProvider('java', {
    provideCompletionItems(model, position) {
      const word = model.getWordUntilPosition(position);
      const range = new monaco.Range(position.lineNumber, word.startColumn, position.lineNumber, word.endColumn);
      return { suggestions: [
        { label: 'sout', detail: '输出一行', text: 'System.out.println(${1:value});' },
        { label: 'main', detail: 'Java 程序入口', text: 'public static void main(String[] args) {\n\t${0}\n}' },
        { label: 'fori', detail: '计数循环', text: 'for (int ${1:i} = 0; ${1:i} < ${2:length}; ${1:i}++) {\n\t${0}\n}' },
      ].map(snippet => ({ label: snippet.label, detail: snippet.detail, kind: monaco.languages.CompletionItemKind.Snippet,
        insertText: snippet.text, insertTextRules: monaco.languages.CompletionItemInsertTextRule.InsertAsSnippet, range })) };
    },
  });
  editor = monaco.editor.create(host.value!, { model: null, theme: 'vs', automaticLayout: true, minimap: { enabled: false },
    fontSize: 14, fontFamily: '"SFMono-Regular", Consolas, monospace', lineHeight: 23, scrollBeyondLastLine: false,
    padding: { top: 16 }, tabSize: 4, insertSpaces: true, renderWhitespace: 'selection', readOnly: props.readonly });
  refresh();
});
watch(() => [props.nodes, props.selected, props.readonly, props.diagnostics], refresh, { deep: true });
onBeforeUnmount(() => { editor?.dispose(); snippets?.dispose(); for (const model of models.values()) model.dispose(); models.clear(); });
</script>

<template><div ref="host" class="editor-host" aria-label="代码编辑器"></div></template>
<style scoped>.editor-host{width:100%;height:100%;min-height:320px;overflow:hidden}</style>

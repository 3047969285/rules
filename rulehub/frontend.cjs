// 只构造语法树，不创建工程、读取 tsconfig、解析 import 或执行源码。
"use strict"
const fs = require("node:fs")
const ts = require(process.argv[2])

// 只有命名的本地函数、模块内未导出的函数和私有方法才适合在文件内判断复用。
function functionInfo(node, file, line) {
  const variable = ts.isVariableDeclaration(node.parent) ? node.parent : null
  const declaration = variable ? variable.parent.parent : node
  const modifiers = [...(ts.getModifiers(declaration) || []), ...(variable ? ts.getModifiers(node) || [] : [])]
  const name = variable?.name || node.name
  const named = name && (ts.isIdentifier(name) || ts.isPrivateIdentifier(name))
  const decorated = ts.canHaveDecorators(node) && ts.getDecorators(node)?.length
  const method = ts.isMethodDeclaration(node)
  const local = method
    ? named && (ts.isPrivateIdentifier(name) || modifiers.some(m => m.kind === ts.SyntaxKind.PrivateKeyword))
    : (variable || ts.isFunctionDeclaration(node)) &&
      (ts.isBlock(declaration.parent) || (ts.isSourceFile(declaration.parent) && ts.isExternalModule(file)))
  const protectedFlags = [ts.SyntaxKind.ExportKeyword, ts.SyntaxKind.DefaultKeyword, ts.SyntaxKind.AsyncKeyword,
    ts.SyntaxKind.OverrideKeyword, ts.SyntaxKind.AbstractKeyword]
  const eligible = Boolean(named && local && !decorated && !node.asteriskToken &&
    !modifiers.some(m => protectedFlags.includes(m.kind)) &&
    !node.parameters.some(p => p.initializer || p.dotDotDotToken || ts.getDecorators(p)?.length))
  const body = node.body
  const straight = !ts.isBlock(body) || (body.statements.length > 0 && body.statements.length <= 2 &&
    body.statements.every(s => ts.isReturnStatement(s) || ts.isVariableStatement(s) || ts.isExpressionStatement(s)))
  const start = decorated
    ? ts.getModifiers(node)?.[0] || node.getChildren(file).find(child => child.kind !== ts.SyntaxKind.SyntaxList)
    : node
  return {
    name: named ? name.getText(file) : "匿名函数或构造器",
    start: line(start.getStart(file)), end: line(node.getEnd() - 1),
    parameters: node.parameters.filter(p => p.name.getText(file) !== "this").length,
    scope: method ? node.parent.getStart(file) + 1 : 0,
    private: eligible, simple: eligible && straight, calls: [], branches: 0, depth: 0
  }
}

function inspect([ext, text]) {
  const file = ts.createSourceFile("input" + ext, text, ts.ScriptTarget.Latest, true)
  const line = offset => file.getLineAndCharacterOfPosition(offset).line + 1
  if (file.parseDiagnostics.length) return { error: line(file.parseDiagnostics[0].start) }
  const functions = []
  const references = new Map()
  const folded = new Set()
  function walk(node, current, depth) {
    if (ts.isClassDeclaration(node) || ts.isClassExpression(node)) {
      functions.push({ classStart: line(node.getStart(file)), end: line(node.getEnd() - 1) })
    }
    if (ts.isIdentifier(node) || ts.isPrivateIdentifier(node)) {
      const id = node.getText(file)
      references.set(id, (references.get(id) || 0) + 1)
    }
    const args = ts.isFunctionLike(node) ? node.parameters :
      (ts.isCallExpression(node) || ts.isNewExpression(node)) && node.arguments
    if (args?.length > 1) {
      let previous = 0
      for (const arg of args) {
        const first = line(arg.getStart(file))
        const last = line(arg.getEnd() - 1)
        if (previous && previous < first && first === last) folded.add(first)
        previous = last
      }
    }
    if (ts.isFunctionLike(node) && node.body) {
      if (current) current.simple = false
      current = functionInfo(node, file, line)
      functions.push(current)
      depth = 0
    }
    if (current && ts.isCallExpression(node)) {
      current.callCount = (current.callCount || 0) + 1
      if (current.callCount > 2) current.simple = false
      const target = node.expression
      if (ts.isIdentifier(target)) current.calls.push([0, target.text])
      if (ts.isPropertyAccessExpression(target) && target.expression.kind === ts.SyntaxKind.ThisKeyword) {
        current.calls.push([current.scope, target.name.getText(file)])
      }
    }
    if (current && (ts.isIfStatement(node) || ts.isIterationStatement(node, false) ||
        ts.isCatchClause(node) || ts.isConditionalExpression(node) || ts.isCaseClause(node))) {
      current.branches++
      if (!(ts.isIfStatement(node.parent) && node.parent.elseStatement === node)) depth++
      current.depth = Math.max(current.depth, depth)
    }
    ts.forEachChild(node, child => walk(child, current, depth))
  }
  walk(file, null, 0)
  const counts = new Uint32Array(file.getLineStarts().length + 1)
  for (let i = 1; i < counts.length; i++) counts[i] = counts[i - 1] + Number(folded.has(i))
  for (const item of functions) {
    if (item.classStart) continue
    item.singleReference = item.private && references.get(item.name) === 2
    item.simple = item.simple && !item.branches && item.singleReference
    item.folded = counts[item.end] - counts[item.start]
  }
  return functions
}

const inputs = JSON.parse(fs.readFileSync(0, "utf8"))
process.stdout.write(JSON.stringify(inputs.map(inspect)))

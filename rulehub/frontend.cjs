// 只构造语法树，不创建工程、读取 tsconfig、解析 import 或执行源码。
"use strict"
const fs = require("node:fs")
const ts = require(process.argv[2])

function inspect([ext, text]) {
  const file = ts.createSourceFile("input" + ext, text, ts.ScriptTarget.Latest, true)
  const line = offset => file.getLineAndCharacterOfPosition(offset).line + 1
  if (file.parseDiagnostics.length) return { error: line(file.parseDiagnostics[0].start) }
  const functions = []
  function walk(node, current, depth) {
    if (ts.isClassDeclaration(node) || ts.isClassExpression(node)) {
      functions.push({ classStart: line(node.getStart(file)), end: line(node.getEnd() - 1) })
    }
    if (ts.isFunctionLike(node) && node.body) {
      let start = node
      if (ts.canHaveDecorators(node) && ts.getDecorators(node)?.length) {
        start = ts.getModifiers(node)?.[0] || node.getChildren(file).find(child => child.kind !== ts.SyntaxKind.SyntaxList)
      }
      const name = node.name || (ts.isVariableDeclaration(node.parent) && node.parent.name)
      current = {
        name: name && ts.isIdentifier(name) ? name.text : "匿名函数或构造器",
        start: line(start.getStart(file)),
        end: line(node.getEnd() - 1),
        parameters: node.parameters.filter(p => p.name.getText(file) !== "this").length,
        branches: 0,
        depth: 0
      }
      functions.push(current)
      depth = 0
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
  return functions
}

const inputs = JSON.parse(fs.readFileSync(0, "utf8"))
process.stdout.write(JSON.stringify(inputs.map(inspect)))

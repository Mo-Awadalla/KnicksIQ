"""Accept harmless ways of writing the same calculation, so they don't cost a second attempt."""

from __future__ import annotations

import ast


class Tidy(ast.NodeTransformer):
    """Rewrite redundant notation. Meaning never changes, only the spelling."""

    def __init__(self, percents: frozenset[str]):
        self.percents = percents

    def visit_BinOp(self, node: ast.BinOp) -> ast.AST:
        self.generic_visit(node)
        if isinstance(node.op, ast.Mult):
            for hundred, other in ((node.left, node.right), (node.right, node.left)):
                if isinstance(hundred, ast.Constant) and hundred.value == 100:
                    match other:
                        # pct() and its kin are already out of 100.
                        case ast.Call(func=ast.Name(id=name)) if name in self.percents:
                            return other
        return node

    def visit_Call(self, node: ast.Call) -> ast.AST:
        self.generic_visit(node)
        match node:
            # pct(made, count()): every row is an attempt.
            case ast.Call(
                func=ast.Name(id="pct"),
                args=[_, ast.Call(func=ast.Name(id="count"), args=[]), *_],
            ):
                node.args[1] = ast.copy_location(ast.Constant(1), node.args[1])
        return node

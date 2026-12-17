import com.sun.source.tree.ClassTree;
import com.sun.source.tree.CompilationUnitTree;
import com.sun.source.tree.DoWhileLoopTree;
import com.sun.source.tree.EnhancedForLoopTree;
import com.sun.source.tree.ForLoopTree;
import com.sun.source.tree.LambdaExpressionTree;
import com.sun.source.tree.MethodTree;
import com.sun.source.tree.Tree;
import com.sun.source.tree.WhileLoopTree;
import com.sun.source.util.JavacTask;
import com.sun.source.util.SourcePositions;
import com.sun.source.util.TreeScanner;
import com.sun.source.util.Trees;
import java.io.BufferedReader;
import java.io.IOException;
import java.io.InputStreamReader;
import java.net.URI;
import java.nio.charset.StandardCharsets;
import java.util.Base64;
import java.util.List;
import javax.tools.Diagnostic;
import javax.tools.DiagnosticCollector;
import javax.tools.JavaFileObject;
import javax.tools.SimpleJavaFileObject;
import javax.tools.ToolProvider;

/** 使用编译器语法树定位声明和循环的重复执行区间 */
public final class JavaStructure extends TreeScanner<Void, ClassTree> {
    private final CompilationUnitTree unit;
    private final SourcePositions positions;

    /** 绑定当前编译单元的坐标 */
    private JavaStructure(CompilationUnitTree unit, SourcePositions positions) {
        this.unit = unit;
        this.positions = positions;
    }

    /** 批量读取内存源码并仅输出结构坐标 */
    public static void main(String[] args) throws IOException {
        var compiler = ToolProvider.getSystemJavaCompiler();
        try (var input = new BufferedReader(new InputStreamReader(System.in, StandardCharsets.UTF_8));
                var files = compiler.getStandardFileManager(null, null, StandardCharsets.UTF_8)) {
            String line;
            while ((line = input.readLine()) != null) {
                var diagnostics = new DiagnosticCollector<JavaFileObject>();
                var source = new SourceText(new String(Base64.getDecoder().decode(line), StandardCharsets.UTF_8));
                // 只请求语法树，禁止注解处理和依赖解析，不生成目标工程的字节码。
                var task = (JavacTask) compiler.getTask(null, files, diagnostics,
                        List.of("-proc:none", "-Xlint:none"), null, List.of(source));
                var units = task.parse();
                for (var issue : diagnostics.getDiagnostics()) {
                    if (issue.getKind() == Diagnostic.Kind.ERROR) {
                        System.out.println("error\t" + issue.getLineNumber());
                        break;
                    }
                }
                for (var unit : units) {
                    new JavaStructure(unit, Trees.instance(task).getSourcePositions()).scan(unit, null);
                }
                System.out.println("!END!");
            }
        }
    }

    /** 输出半开区间供调用方映射到原始源码 */
    private void emit(String kind, Tree node, String extra) {
        if (node != null) {
            long start = positions.getStartPosition(unit, node);
            long end = positions.getEndPosition(unit, node);
            System.out.println(kind + "\t" + start + "\t" + end + "\t" + extra);
        }
    }

    /** 区分顶层类型和匿名类的成员归属 */
    @Override
    public Void visitClass(ClassTree node, ClassTree owner) {
        emit("type", node, owner == null || node.getSimpleName().length() == 0 ? "" : "nested");
        return super.visitClass(node, node);
    }

    /** 标识接口声明与方法体并恢复构造器名称 */
    @Override
    public Void visitMethod(MethodTree method, ClassTree owner) {
        if (method.getBody() == null) {
            emit("declaration", method, "");
        } else if (owner != null) {
            String name = (method.getReturnType() == null ? owner.getSimpleName() : method.getName()).toString();
            long scope = positions.getStartPosition(unit, owner);
            long body = positions.getStartPosition(unit, method.getBody());
            for (var annotation : method.getModifiers().getAnnotations()) {
                emit("annotation", annotation, "");
            }
            emit("method", method, body + "\t" + scope + "\t" + method.getParameters().size()
                    + "\t" + name + "\t" + owner.getSimpleName());
        }
        return super.visitMethod(method, owner);
    }

    /** 同时处理表达式和语句块形式的匿名函数 */
    @Override
    public Void visitLambdaExpression(LambdaExpressionTree lambda, ClassTree owner) {
        emit("lambda", lambda, Integer.toString(lambda.getParameters().size()));
        return super.visitLambdaExpression(lambda, owner);
    }

    /** 标记每轮会执行的区间并保留一次性取数边界 */
    @Override
    public Void scan(Tree node, ClassTree owner) {
        if (node instanceof ForLoopTree loop) {
            emit("repeat", loop.getCondition(), "");
            for (var update : loop.getUpdate()) {
                emit("repeat", update, "");
            }
            emit("repeat", loop.getStatement(), "");
        } else if (node instanceof EnhancedForLoopTree loop) {
            emit("repeat", loop.getStatement(), "");
        } else if (node instanceof DoWhileLoopTree || node instanceof WhileLoopTree) {
            emit("repeat", node, "");
        }
        return super.scan(node, owner);
    }
}

/** 为单文件启动器提供只读的内存源码 */
final class SourceText extends SimpleJavaFileObject {
    private final String source;

    /** 使用固定虚拟路径隔离工程目录 */
    SourceText(String source) {
        super(URI.create("memory:///Input.java"), Kind.SOURCE);
        this.source = source;
    }

    /** 返回本次输入的文本 */
    @Override
    public CharSequence getCharContent(boolean ignoreEncodingErrors) {
        return source;
    }
}

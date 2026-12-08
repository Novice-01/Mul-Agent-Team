package com.agentroom.app

import com.agentroom.app.net.Step

/**
 * 把「过程步骤」翻译成一行行能读的话。
 *
 * 出发点：步骤原本是给机器看的（`$ bash -lc "rg -n TODO src"` + 三屏输出），
 * 直接摆到手机上等于把日志贴在聊天里——用户得自己从一堆 shell 里认出
 * 「刚才到底干了什么」。所以这里只做一件事：每条给它一个人话标签，
 * 一句话能读完；细节想看的再点开。
 *
 * 这套「先一句话、再细看、再全文」的三级结构参考了 t3code 的 work log：
 * 折叠态是一行摘要，展开是一行一条，点某条才出输出。
 */
object WorkLog {

    enum class Action { COMMAND, READ, SEARCH, EDIT, THINK, TOOL, OTHER }

    enum class State { RUNNING, OK, FAILED, STOPPED, NEUTRAL }

    /** 一条可显示的工作项。detail 为空表示没什么可展开的。 */
    class Item(
        val action: Action,
        val state: State,
        val label: String,
        val detail: String,
        val step: Step,
    )

    /** 命令名 → 更贴切的动词。认不出来就老实说「运行」。 */
    private val READ_CMDS = setOf("cat", "head", "tail", "bat", "less", "more", "nl", "wc")
    private val SEARCH_CMDS = setOf("rg", "grep", "ag", "ack", "fd", "find", "locate")
    private val TEST_CMDS = setOf("pytest", "jest", "vitest", "mocha", "tox", "ctest")
    private val EDIT_CMDS = setOf("rm", "mv", "cp", "mkdir", "touch", "chmod", "ln")

    /** shell 包装前缀：`bash -lc "..."`、`/bin/zsh -c '...'` 这类要先剥掉 */
    private val SHELLS = setOf("bash", "sh", "zsh", "fish", "cmd", "powershell", "pwsh")
    private val SHELL_FLAGS = setOf("-c", "-lc", "-ic", "/c", "-command")

    fun items(steps: List<Step>): List<Item> = steps.mapNotNull { step ->
        val raw = step.title.trim()
        when (step.type) {
            "reasoning" -> {
                val thought = collapse(step.detail.ifBlank { raw })
                if (thought.isEmpty()) null
                else Item(Action.THINK, State.NEUTRAL, clip(thought, 90), step.detail, step)
            }
            "file" -> {
                val paths = filePaths(step)
                if (paths.isEmpty()) null
                else {
                    val head = paths.first()
                    val more = paths.size - 1
                    val label = "修改 " + head + if (more > 0) " +$more" else ""
                    Item(Action.EDIT, State.OK, label, step.detail, step)
                }
            }
            "command" -> commandItem(step)
            "tool" -> {
                val name = raw.ifBlank { "工具" }
                Item(Action.TOOL, stateOf(step), "调用 $name", step.detail, step)
            }
            else -> if (raw.isEmpty()) null
                else Item(Action.OTHER, stateOf(step), raw, step.detail, step)
        }
    }

    private fun commandItem(step: Step): Item {
        val cmd = step.title.trim().removePrefix("$").trim()
        val (prog, argv) = split(cmd)
        val state = stateOf(step)
        val label = when {
            state == State.RUNNING -> "正在运行 " + describe(prog, argv)
            state == State.FAILED -> describe(prog, argv) + " 失败" +
                (step.exitCode?.let { " · exit $it" } ?: "")
            state == State.STOPPED -> describe(prog, argv) + " 已停止"
            else -> "已" + verb(prog, argv) + target(prog, argv)
        }
        val action = when (prog) {
            in READ_CMDS -> Action.READ
            in SEARCH_CMDS -> Action.SEARCH
            in EDIT_CMDS -> Action.EDIT
            else -> Action.COMMAND
        }
        return Item(action, state, label, buildString {
            append(cmd)
            if (step.detail.isNotBlank()) append('\n').append(step.detail)
        }.trim(), step)
    }

    /** 「动作」部分，不带宾语：运行 / 读取 / 搜索 / 修改 / 测试 */
    private fun verb(prog: String, argv: List<String>): String = when {
        prog in READ_CMDS -> "读取"
        prog in SEARCH_CMDS -> "搜索"
        prog == "git" -> "运行"
        prog in TEST_CMDS || (prog in setOf("go", "cargo", "npm", "pnpm", "yarn") &&
            argv.getOrNull(0) == "test") -> "运行测试"
        prog in EDIT_CMDS -> "整理"
        else -> "运行"
    }

    private fun target(prog: String, argv: List<String>): String {
        val first = argv.firstOrNull { !it.startsWith("-") }
        return when {
            prog == "git" -> first?.let { " git $it" } ?: " git"
            first == null -> " " + label(prog)
            else -> " " + clip(shrink(first), 40)
        }
    }

    private fun describe(prog: String, argv: List<String>): String =
        verb(prog, argv) + target(prog, argv)

    /** 长路径只留文件名，行宽有限，`/Users/x/a/b/c.ts` 里有用的是 c.ts */
    private fun shrink(s: String): String {
        val t = s.trim().trim('"', '\'')
        if (t.length <= 42) return t
        val cut = maxOf(t.lastIndexOf('/'), t.lastIndexOf('\\'))
        return if (cut >= 0 && cut < t.length - 1) t.substring(cut + 1) else t
    }

    private fun label(prog: String): String {
        val cut = maxOf(prog.lastIndexOf('/'), prog.lastIndexOf('\\'))
        return if (cut >= 0) prog.substring(cut + 1) else prog
    }

    /**
     * 拆出「真正执行的程序」和参数。
     * 一层层剥 shell 包装：`bash -lc "rg -n foo"` → `rg -n foo`。
     * 外部命令的绝对路径也去掉，`/opt/homebrew/bin/rg` → `rg`。
     */
    private fun split(cmd: String): Pair<String, List<String>> {
        var rest = cmd
        var guard = 0
        while (guard++ < 3) {
            val parts = shellSplit(rest)
            if (parts.isEmpty()) break
            val head = label(parts[0])
            if (head !in SHELLS) break
            val idx = parts.indexOfFirst { it in SHELL_FLAGS }
            if (idx < 0 || idx + 1 >= parts.size) break
            rest = parts.drop(idx + 1).joinToString(" ")
        }
        // 前缀赋值：FOO=bar rg x
        var parts = shellSplit(rest)
        while (parts.isNotEmpty() && parts[0].matches(Regex("^[A-Za-z_][A-Za-z0-9_]*=.*"))) {
            parts = parts.drop(1)
        }
        if (parts.isEmpty()) return "" to emptyList()
        return label(parts[0]) to parts.drop(1)
    }

    /** 够用就行的分词：认双引号/单引号，其余按空白切（不处理管道/重定向语义） */
    private fun shellSplit(s: String): List<String> {
        val out = ArrayList<String>()
        val cur = StringBuilder()
        var quote = ' '
        var any = false
        for (c in s) {
            when {
                quote != ' ' -> if (c == quote) quote = ' ' else cur.append(c)
                c == '"' || c == '\'' -> { quote = c; any = true }
                c.isWhitespace() -> if (any || cur.isNotEmpty()) { out.add(cur.toString()); cur.setLength(0); any = false }
                else -> cur.append(c)
            }
        }
        if (any || cur.isNotEmpty()) out.add(cur.toString())
        return out
    }

    private fun stateOf(step: Step): State {
        step.exitCode?.let { return if (it == 0) State.OK else State.FAILED }
        return when (step.status.lowercase()) {
            "in_progress", "inprogress", "running", "started", "pending" -> State.RUNNING
            "failed", "error" -> State.FAILED
            "declined", "cancelled", "canceled", "aborted", "stopped" -> State.STOPPED
            "completed", "complete", "done", "success" -> State.OK
            else -> if (step.detail.isNotBlank() || step.type != "reasoning") State.OK else State.NEUTRAL
        }
    }

    private fun filePaths(step: Step): List<String> {
        val out = ArrayList<String>()
        for (line in step.detail.split('\n')) {
            val t = line.trim()
            if (t.isEmpty()) continue
            val p = t.removePrefix("add ").removePrefix("modify ").removePrefix("delete ")
                .removePrefix("update ").removePrefix("A ").removePrefix("M ").removePrefix("D ")
                .trim()
            if (p.isNotEmpty()) out.add(shrink(p))
        }
        if (out.isEmpty() && step.title.isNotBlank() && step.title != "修改文件") {
            out.add(shrink(step.title))
        }
        return out.distinct()
    }

    /** 折叠态的摘要：`12 步 · 3 条命令 · 5 个文件 · 1 次失败` */
    fun summary(items: List<Item>): String {
        if (items.isEmpty()) return ""
        val commands = items.count { it.action == Action.COMMAND || it.action == Action.READ || it.action == Action.SEARCH }
        val edits = items.count { it.action == Action.EDIT }
        val thoughts = items.count { it.action == Action.THINK }
        val tools = items.count { it.action == Action.TOOL }
        val failed = items.count { it.state == State.FAILED }

        val bits = ArrayList<String>(4)
        bits.add("${items.size} 步")
        if (commands > 0) bits.add("$commands 条命令")
        if (edits > 0) bits.add("$edits 个文件")
        if (tools > 0) bits.add("$tools 次工具")
        // 全是思考的时候上面都不加，光「3 步」看不出是思考
        if (bits.size == 1 && thoughts > 0) bits.add("$thoughts 段思考")
        if (failed > 0) bits.add("$failed 次失败")
        return bits.joinToString(" · ")
    }

    fun hasFailure(items: List<Item>): Boolean = items.any { it.state == State.FAILED }

    fun isRunning(items: List<Item>): Boolean = items.any { it.state == State.RUNNING }

    fun collapse(s: String): String =
        s.replace(Regex("\\s+"), " ").trim().removePrefix("#").trim()

    fun clip(s: String, n: Int): String =
        if (s.length <= n) s else s.take(n - 1).trimEnd() + "…"
}

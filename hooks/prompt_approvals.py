#!/usr/bin/env python3
"""UserPromptSubmit hook for Claude Code and Codex; adapters/antigravity runs it for each message of the user's.

Asking for a write is approving it: when the user's message names a service guard_mcp.py guards
(Linear, Slack, Gmail, Calendar, or one the local rules file declares), or one of Impeccable's project files
design_files.py guards, writes to it are allowed until the user's next message. A DROP or TRUNCATE statement
guard_bash.py refuses needs more than a mention: the message opens with the line `allow <statement>`, or does nothing
but ask for it in plain words ("Sí, borra las bases de prueba", "drop the test databases"). The same holds for
`gh pr merge` and a push to a protected branch: an opening `allow gh pr merge` or `allow git push main` line, or a
plain request ("mergéalo", "push to main"), allows it until the next message (guard_bash.action_approval_names).
A yes to the agent's offer approves too: when the agent's last message ends asking whether to write to a guarded
service, naming it ("¿Quieres que la cree en Linear?"), and the user's message accepts it ("Sí, crea la tarea en
WCCOM…", "dale", "go ahead"), that service is approved until the next message. Only the transcript's tail is read, and
anything it can't show for sure (a missing or corrupt file, a turn that ended on a tool call) approves nothing.
Answering on a pull request where bin/review-requests left the user a question takes a message that is only a yes, to an
offer to publish ("¿Lo publico?"), or an order to publish it ("publícalo", "post it"): anything else revises the draft.
Only the user's own messages reach this hook, and the fixed one bin/review-requests opens a session with, so an agent
can't grant itself one: it can word the question, but the user has to accept it. Mentioning the service only to read
from it approves writes for that turn too, but a link, its label or an email address with its name in it doesn't
mention it. Each message first clears the last one's approvals:
a folder that can't be removed is moved aside, and one that can't be moved either blocks the message.
The objects guard_mcp.py records a session's approved writes to outlast the user's messages: this hook only deletes
the ones older than guard_mcp.OBJECT_APPROVAL_HOURS.
"""
import json
import os
import re
import shlex
import shutil
import sys
import time
import unicodedata

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import design_files  # noqa: E402
import guard_mcp  # noqa: E402

STALE_SECONDS = 24 * 3600
TRANSCRIPT_TAIL_BYTES = 256 * 1024  # this hook runs on every message: a transcript grows to hundreds of MB
# Written without accents, as plain() leaves text. An offer's verb opens its phrase ("¿la creo?", "¿quieres que la
# cree?", "¿puedo crearla?", "want me to create…?"); a verb that offers a read as often ("abro", "open", "make", "log",
# "dejo") is left out, and so are orders that as often revise the draft ("cambia", "add", "edit"): those approve nothing.
SPANISH_OFFERS = {  # infinitive: first person present, first person subjunctive
    "crear": ("creo", "cree"), "actualizar": ("actualizo", "actualice"), "anadir": ("anado", "anada"),
    "publicar": ("publico", "publique"), "comentar": ("comento", "comente"), "cerrar": ("cierro", "cierre"),
    "reabrir": ("reabro", "reabra"), "mover": ("muevo", "mueva"), "asignar": ("asigno", "asigne"),
    "archivar": ("archivo", "archive"), "subir": ("subo", "suba"), "registrar": ("registro", "registre"),
    "apuntar": ("apunto", "apunte"), "editar": ("edito", "edite"), "cambiar": ("cambio", "cambie"),
    "borrar": ("borro", "borre"), "eliminar": ("elimino", "elimine"), "escribir": ("escribo", "escriba"),
    "marcar": ("marco", "marque"), "enlazar": ("enlazo", "enlace"), "adjuntar": ("adjunto", "adjunte"),
    "enviar": (r"envio(?! de (?!nuevo\b))", "envie"), "reenviar": (r"reenvio(?! de (?!nuevo\b))", "reenvie"),
    "mandar": ("mando", "mande"), "responder": ("respondo", "responda"), "contestar": ("contesto", "conteste"),
    "programar": ("programo", "programe"), "agendar": ("agendo", "agende")}
NOUNS = ("archivo", "cambio", "registro")  # as often nouns: "¿Archivo de Linear, lo reviso?"
TO_YOU = r"(?! (?:.* to )?you\b)"
ENGLISH_OFFERS = ("create", "file", "add", "post", "publish", "update", "comment", "close", "reopen", "move", "assign", "archive",
                  "submit", "edit", "change", "delete", "remove", f"write{TO_YOU}", "mark", "attach", "rename", "label",
                  "raise", f"send{TO_YOU}", "reply", "respond", f"forward{TO_YOU}", "schedule")
SPANISH_ORDERS = ("crea", "publica", "sube", "registra", "apunta", "actualiza", "comenta", "cierra", "reabre",
                  "asigna", "archiva", "borra", "elimina", "adjunta", "enlaza", "procede",
                  # "envíame el texto" and "responde a mi pregunta" ask for it in the chat
                  "envia(?!me|nos)", "reenvia(?!me|nos)", "manda(?!me|nos)", r"responde(?!me|nos| a mis?\b)",
                  r"contesta(?!me|nos| a mis?\b)", r"programa(?= ?l[ao]s?\b)", r"agenda(?= ?l[ao]s?\b)")
TO_ME = r"(?! (?:.* to )?(?:me|us)\b)"
ENGLISH_ORDERS = ("create", "file", "post", "publish", "submit", "update", "comment", "close", "reopen", "assign", "archive",
                  "delete", "attach", "proceed", f"send{TO_ME}", f"forward{TO_ME}", "schedule",
                  r"reply(?! (?:to )?(?:me|my|us)\b)")
CLITICS = r"(?:(?:me|te|se|nos|le|les)(?:la|lo|las|los)?|la|lo|las|los)?"
PRONOUN = r"(?:(?:te|se|me) )?(?:(?:la|lo|las|los|le|les) )?"
WRITE_OFFER = re.compile(
    r"(?:(?:so|ok|okay|then|great|entonces|vale|bueno|y|and) )?(?:"
    rf"(?:quieres|prefieres|deseas|te parece bien|te parece) que {PRONOUN}"
    rf"(?:{'|'.join(subj for _, subj in SPANISH_OFFERS.values())})"
    rf"|{PRONOUN}(?:{'|'.join(present for present, _ in SPANISH_OFFERS.values() if present not in NOUNS)})(?! que\b)"
    rf"|{PRONOUN}(?:{'|'.join(verb[:-2] + {'ar': 'amos', 'er': 'emos', 'ir': 'imos'}[verb[-2:]] for verb in SPANISH_OFFERS)})"
    rf"|(?:puedo|podria|debo|deberia|me dejas|voy a|vamos a) (?:{'|'.join(SPANISH_OFFERS)}){CLITICS}"
    r"|(?:(?:do you |would you )?(?:want|like) me to|should i|shall i|can i|could i|may i|i can|i could|let me) "
    rf"(?:go ahead and |just |now )?(?:{'|'.join(ENGLISH_OFFERS)}))\b")
# "¿Te envío el hilo?" offers to show it in the chat.
CHAT_OFFER = re.compile(r"\bte (?:l[ao]s? )?(?:(?:re)?envi|mand|escrib)|(?:enviar|mandar|escribir)te")
# After a yes, "envíame el texto" asks for the chat instead; "sí, y mándame el enlace" asks for both.
CHAT_ORDER = re.compile(r"(?:(?:re)?envia|manda|responde|contesta)(?:(?:me|nos)| a mis?\b)|"
                        r"(?:send|forward|reply) (?:.*to )?(?:me|my|us)\b")
YES_WORDS = (r"si|sip|yes|yep|yeah|yup|ok|okay|okey|vale|claro|dale|venga|adelante|perfecto|perfect|genial|great|sure|"
             r"bien|good|hazlo|do it|go ahead|go for it|please do|de acuerdo|por supuesto|of course|sounds good|"
             r"let'?s do it|absolutely|exacto|correcto|procede|proceed")
FILLERS = r"bueno|pues|please|por favor|gracias|thanks|thank you|m+|u+h?m+|oh|ah|y|and|entonces|so|then|ahora|now"
MARKDOWN_LINK = re.compile(r"\[(?:[^\[\]\n]|\[[^\[\]\n]{0,99}\]){0,300}\]"  # its label may hold brackets, its URL parentheses
                           r"\((?:[^()\s]|\([^()\s]*\)){0,2000}(?: \"[^\"\n]{0,300}\")?\)")
LINK = re.compile(r"://|\w@\w|\w\.(?:[a-z0-9]|[A-Z]{2})")  # a URL, an email address, slack.com; not "por Slack.Gracias"
# The first clause is nothing but a yes: "si" with more after it is an if ("Si puedes, primero…").
YES = re.compile(rf"(?:(?:{FILLERS}) )*(?:{YES_WORDS})(?: (?:{YES_WORDS}|{FILLERS}))*")
WRITE_ORDER = re.compile(rf"(?:(?:{FILLERS}|{YES_WORDS}) )*"
                         rf"(?:(?:{'|'.join(SPANISH_ORDERS)}){CLITICS}|(?:{'|'.join(ENGLISH_ORDERS)}))\b")
# An order to send the text out, and not one that revises it ("update the draft", "sube esa frase al principio").
PUBLISH_ORDER = re.compile(rf"(?:^|[,.;:!¡\n])\W*(?:(?:{FILLERS}|{YES_WORDS})\W+)*"
                           r"(?:(?:publica|sube|envia|manda)(?:se)?l[ao]s?\b|publica (?:el|la|tu) (?:texto|comentario|respuesta|borrador)\b|"
                           rf"(?:post|publish|submit|send{TO_ME}) (?:it|this|that|the (?:text|comment|reply|draft))\b|"
                           r"(?:publica|publish|post)\W*$)")
PUBLISH_OFFER = re.compile(r"\b(?:publi|post|submit|send|sub[aio]|envi|mand|com+ent|reply|respon|contest)")
# A clause that only says no ("sí, pero no", "claro que no", "ok, mejor no"), unlike a "no" in a detail ("pero no
# urgente"), and the words that hold, retract or redirect wherever they are.
REFUSAL_CLAUSE = re.compile(rf"(?:(?:{FILLERS}|{YES_WORDS}|pero|but|que|mejor|ya|hace falta) )*"
                            rf"(?:no|not|nope|nah|stop|para)(?: (?:{FILLERS}|hace falta|ahora|now|todavia|yet))*")
# With an hour, "tomorrow" is when the event is, not a "not today".
SCHEDULED = re.compile(r"\b((?:programa|agenda|schedule)[^,.;:!?\n]{0,60}?) (?:manana|tomorrow)(?= (?:a las?|at) \d)")
HOLD = re.compile(
    r"\?|^\W*(?:no|nope|nah|stop)\b|\b(?:no (?:la|lo|las|los|le|les|me|te|se|en)\b|no (?:crees|hagas|toques|"
    r"publiques|subas|sigas|uses|envies|reenvies|mandes|respondas|contestes|programes|agendes)\b|don'?t|do not|"
    r"not yet|not now|todavia|aun no|ahora no|mas tarde|manana|later|tomorrow|esper\w*|wait|hold|cancel\w*|"
    r"dejalo|olvidalo|forget|never ?mind|skip|let'?s not|primero|antes|first|before|ensena\w*|muestra\w*|"
    r"show me|let me see|dejame ver|that'?s all|eso es todo|nada mas|instead|en vez|en lugar)\b")


def plain(text):
    return "".join(c for c in unicodedata.normalize("NFD", text) if not unicodedata.combining(c)).lower()


def accepts(prompt):
    """The user's message says yes, or tells the agent to write: its first clause is nothing but a yes, or one of its
    clauses opens with an order to write ("En el equipo WCCOM, créala"). A question back, a refusal, a hold or a
    "show me first" accepts nothing, though a "no" in a detail doesn't refuse ("Sí, créala, pero no urgente")."""
    said = SCHEDULED.sub(r"\1", plain(prompt).replace("’", "'").strip())
    clauses = [" ".join(re.findall(r"[\w']+", clause)) for clause in re.split(r"[,.;:!¡\n]", said)]
    clauses = [clause for clause in clauses if clause]
    if not clauses or HOLD.search(said) or any(REFUSAL_CLAUSE.fullmatch(clause) for clause in clauses):
        return False
    return any(WRITE_ORDER.match(clause) for clause in clauses) or bool(
        YES.fullmatch(clauses[0]) and not any(CHAT_ORDER.match(clause) for clause in clauses))


def last_agent_message(transcript, prompt):
    """The agent's last message before the user's `prompt`, from the tail of a Claude Code or Antigravity transcript or
    a Codex rollout, or None when the tail doesn't show one: the turn ended on a tool call, an older message of the
    user's comes first, the message is longer than the tail. Raises OSError, and ValueError on a corrupt tail."""
    with open(transcript, "rb") as fh:
        skipped = max(0, os.fstat(fh.fileno()).st_size - TRANSCRIPT_TAIL_BYTES)
        fh.seek(skipped)
        tail = fh.read(TRANSCRIPT_TAIL_BYTES)
    if skipped:
        tail = tail.partition(b"\n")[2]  # the line the tail cut into
    try:
        lines = tail.decode().splitlines()
    except UnicodeDecodeError:
        raise ValueError("the transcript isn't UTF-8") from None
    texts, passed_prompt = [], False

    def current_prompt(text):
        nonlocal passed_prompt
        if texts or passed_prompt or not isinstance(text, str) or text.strip() != prompt.strip():
            return False
        passed_prompt = True  # this message, already written
        return True

    for number, line in enumerate(reversed(lines)):
        if not line.strip():
            continue
        try:
            entry = json.loads(line)
        except (ValueError, RecursionError):
            raise ValueError(f"line {len(lines) - number} of the tail doesn't parse") from None
        if not isinstance(entry, dict):
            raise ValueError(f"line {len(lines) - number} of the tail isn't an entry")
        if entry.get("source") == "SYSTEM":  # Antigravity: a stop hook's answer, a message from a subagent
            continue
        if entry.get("type") == "PLANNER_RESPONSE" and not entry.get("tool_calls"):  # Antigravity
            texts.insert(0, str(entry.get("content") or ""))
            continue
        if "source" in entry and entry.get("type") != "system":  # Antigravity: a tool call, its result, a user's message
            said = re.match(r"<USER_REQUEST>\n(.*)\n</USER_REQUEST>", str(entry.get("content") or ""), re.S)
            if entry["source"] == "USER_EXPLICIT" and said and current_prompt(said.group(1)):
                continue
            return "\n\n".join(texts) if texts else None
        event = entry.get("payload")
        if entry.get("type") == "event_msg":  # Codex
            if not isinstance(event, dict):
                return None
            if event.get("type") == "task_complete":
                said = event.get("last_agent_message")
                return said if isinstance(said, str) and not texts else None
            if event.get("type") == "turn_aborted" or (event.get("type") == "user_message"
                                                        and not current_prompt(event.get("message"))):
                return None
            continue
        if entry.get("type") not in ("user", "assistant") or entry.get("isSidechain") or entry.get("isMeta"):
            continue
        content = entry["message"].get("content") if isinstance(entry.get("message"), dict) else None
        blocks = [{"type": "text", "text": content}] if isinstance(content, str) else content
        if not isinstance(blocks, list) or (entry["type"] == "user" and not blocks):
            return None  # a message this can't read could be anything, an older message of the user's too
        for block in reversed(blocks):
            kind = block.get("type") if isinstance(block, dict) else None
            if entry["type"] == "assistant" and kind == "text":
                texts.insert(0, str(block.get("text") or ""))
            elif entry["type"] == "assistant" and kind in ("thinking", "redacted_thinking"):
                continue
            elif not (entry["type"] == "user" and kind == "text" and current_prompt(block.get("text"))):
                # a tool call or its result, or the user's message that opened the agent's turn
                return "\n\n".join(texts) if texts else None
    return None if skipped else "\n\n".join(texts) or None  # the line the tail cut into could be more of this run


def named_services(text, services):
    """The services the text names, outside links and email addresses."""
    words = " ".join(word for word in MARKDOWN_LINK.sub(" ", text).split() if not LINK.search(word))
    return sorted(s for s in services if re.search(rf"(?<!\w){re.escape(s)}(?!\w)", words, re.I))


def last_offer(message):
    """The question the agent's message ends with, and the phrases in it that offer to write, which open a clause of it.
    With a "no" or an alternative in it, it offers nothing."""
    text = (message or "").rstrip(" \t\n*_)")
    if not text.endswith("?"):
        return "", []
    body = text[:-1]
    ends = [match.end() for match in re.finditer(r"\n[ \t]*\n|[.!?]\s", body)]  # a paragraph or a sentence
    question = body[ends[-1] if ends else 0:]
    said = plain(question).replace("’", "'")
    said = said[said.rfind("¿") + 1:]
    if re.search(r"\b(?:no|not|nunca|never|o|or)\b|n't\b", said):
        return question, []
    offers = [WRITE_OFFER.match(clause.strip(" \t*_#>-")) for clause in re.split(r"[,:;\n]", said)]
    return question, [offer.group() for offer in offers if offer and not CHAT_OFFER.search(offer.group())]


def offered_services(message, services):
    """The services the agent's message ends offering to write to."""
    question, offers = last_offer(message)
    if not offers:
        return []
    # "Como Linear está caído, ¿la creo en GitHub?" offers GitHub; "En Linear, ¿la creo?" still offers Linear.
    return named_services(question[question.rfind("¿") + 1:], services) or named_services(question, services)


def approves_answer(prompt, message):
    """The user agrees to publish the text the agent has shown them, `message` being the agent's last one, as it is."""
    if not accepts(prompt):
        return False
    said = " ".join(re.findall(r"[\w']+", plain(prompt).replace("’", "'")))
    return bool(PUBLISH_ORDER.search(plain(prompt)) or (YES.fullmatch(said) and any(map(PUBLISH_OFFER.search, last_offer(message)[1]))))


def main():
    try:
        payload = json.load(sys.stdin)
    except ValueError:
        return 0
    session = re.sub(r"[^\w-]", "", str(payload.get("session_id") or ""))
    if not session:
        return 0
    last_turn = os.path.join(guard_mcp.TURN_APPROVALS, session)
    try:
        shutil.rmtree(last_turn)
    except FileNotFoundError:
        pass
    except OSError as error:
        # A name no session folder can have (they are [\w-] only), so no guard reads it; the sweep below removes it
        # once it is stale.
        aside = f"{last_turn}.unremoved-{time.time_ns()}"
        try:
            os.rename(last_turn, aside)
        except OSError as rename_error:
            try:
                emptied = not os.listdir(last_turn)  # only the folder itself stayed: it grants nothing
            except OSError:  # unreadable: it may still hold approvals
                emptied = False
            if not emptied:
                parent, folder = shlex.quote(guard_mcp.TURN_APPROVALS), shlex.quote(last_turn)
                print(f"The last message's approvals in {last_turn} couldn't be removed ({error}) or moved aside "
                      f"({rename_error}), so they would still be in force for this one. Remove that folder "
                      f"(`chmod u+w {parent} && chmod -R u+w {folder} && rm -rf {folder}`), then send the message "
                      "again.", file=sys.stderr)
                return 2
    os.makedirs(guard_mcp.TURN_APPROVALS, exist_ok=True)
    for name in os.listdir(guard_mcp.TURN_APPROVALS):  # sessions long gone
        path = os.path.join(guard_mcp.TURN_APPROVALS, name)
        try:
            if time.time() - os.path.getmtime(path) > STALE_SECONDS:
                shutil.rmtree(path)
        except OSError:  # another session's hook removed it first, or it stays: no live session reads it
            pass
    for folder, _, records in os.walk(guard_mcp.SESSION_APPROVALS, topdown=False):
        for name in records:
            path = os.path.join(folder, name)
            try:
                if time.time() - os.path.getmtime(path) > guard_mcp.OBJECT_APPROVAL_HOURS * 3600:
                    os.remove(path)
            except OSError:
                pass
        if folder != guard_mcp.SESSION_APPROVALS:
            try:
                os.rmdir(folder)  # only once it's empty
            except OSError:
                pass
    prompt = str(payload.get("prompt") or "")
    named, last = named_services(prompt, guard_mcp.guarded_services()), None
    transcript = payload.get("transcript_path")
    if transcript and accepts(prompt):  # only then: most messages need no transcript
        try:
            last = last_agent_message(str(transcript), prompt)
            offered = offered_services(last, guard_mcp.guarded_services())
        except (OSError, ValueError) as error:
            offered = []
            print(json.dumps({"systemMessage": f"The kit couldn't read the transcript ({error}): a yes to the agent's "
                                               "offer approves nothing this turn. Name the service to approve it."}))
        named = sorted(set(named) | set(offered))
    named += design_files.approval_names(prompt)
    import guard_bash  # after the clearing: if it fails to load, the last turn's approvals are already gone
    named += guard_bash.database_approval_names(prompt) + guard_bash.action_approval_names(prompt)
    named += [guard_bash.ANSWER] if approves_answer(prompt, last) else []
    if named:
        os.makedirs(os.path.join(guard_mcp.TURN_APPROVALS, session), exist_ok=True)  # emptied, not removed
        for service in named:
            open(os.path.join(guard_mcp.TURN_APPROVALS, session, service), "w").close()
    return 0


if __name__ == "__main__":
    sys.exit(main())

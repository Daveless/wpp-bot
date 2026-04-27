const { Client, LocalAuth } = require('whatsapp-web.js');
const qrcode = require('qrcode-terminal');
const express = require('express');
const axios = require('axios');
require('dotenv').config();

const app = express();
app.use(express.json());

// ─── Configuraciones ───────────────────────────────────────────────────────────
const BRAIN_API_URL = process.env.BRAIN_API_URL || 'http://localhost:8000';
const PORT = process.env.PORT || 3000;
const ADMIN_NUMBER = process.env.ADMIN_NUMBER || '593993272165';
const ADMIN_CHAT_ID = `${ADMIN_NUMBER}@c.us`;
const EXCLUDED_GROUP = (process.env.EXCLUDED_GROUP_NAME || '').trim().toLowerCase();
const FLUSH_BATCH = parseInt(process.env.FLUSH_BATCH_SIZE || '20', 10);
const FLUSH_HOURS = parseInt(process.env.FLUSH_INTERVAL_HOURS || '24', 10);

// ─── Buffer de mensajes por grupo ──────────────────────────────────────────────
// Estructura: { [groupId]: { messages: [], timer: TimeoutHandle, groupName: '' } }
const groupBuffers = {};

// ─── Cliente WhatsApp ───────────────────────────────────────────────────────────
const client = new Client({
    authStrategy: new LocalAuth(),
    puppeteer: {
        executablePath: '/Applications/Google Chrome.app/Contents/MacOS/Google Chrome',
        args: ['--no-sandbox', '--disable-setuid-sandbox']
    }
});

client.on('qr', (qr) => {
    qrcode.generate(qr, { small: true });
    console.log('📱 Escanea el código QR con tu WhatsApp para iniciar sesión.');
});

client.on('ready', () => {
    console.log('✅ Cliente de WhatsApp listo!');
    console.log(`🔕 Grupo excluido de ingesta: "${EXCLUDED_GROUP}"`);
    console.log(`📦 Flush al llegar a ${FLUSH_BATCH} mensajes o cada ${FLUSH_HOURS}h`);
});

// ─── Listener principal de mensajes ────────────────────────────────────────────
client.on('message_create', async msg => {
    // Ignorar estados de WhatsApp
    if (msg.from === 'status@broadcast') return;

    // ── Mensajes de GRUPOS ──────────────────────────────────────────────────
    if (msg.isGroupMsg) {
        const chat = await msg.getChat();
        const groupName = chat.name || '';

        // Excepción: Grupo de prueba activo para el Chatbot
        if (groupName.trim().toLowerCase() === 'test - wpp' && !msg.fromMe) {
            console.log(`🤖 [TEST GROUP] Mensaje de ${msg.author}: ${msg.body}`);
            try {
                await axios.post(`${BRAIN_API_URL}/api/messages/incoming`, {
                    phone_number: msg.from, // groupId (e.g. xxx-yyy@g.us)
                    text: msg.body
                });
            } catch (error) {
                console.error('Error procesando mensaje en grupo de prueba:', error.message);
            }
        }

        // Continúa con la ingesta habitual del grupo
        await handleGroupMessage(msg, groupName);
        return;
    }

    // ── Mensajes DIRECTOS (Admin y Chatbot) ─────────────────────────────────
    if (!msg.isGroupMsg && !msg.fromMe) {
        try {
            const contact = await msg.getContact();
            const phoneNumber = contact.number;
            if (!phoneNumber) return;
            const chatId = `${phoneNumber}@c.us`;

            // 1. Verificar si es una decisión administrativa (solo el admin puede)
            if (phoneNumber === ADMIN_NUMBER) {
                const wasAdminDecision = await handleAdminDecision(msg.body.trim());
                if (wasAdminDecision) return; 
            } else {
                // ⚠️ MODO TEST: Ignorar sin imprimir logs ni responder a números privados externos
                return;
            }

            // 2. Flujo normal: enviar al chatbot (Solo llegará aquí si es el Admin validado arriba)
            console.log(`💬 Mensaje de soporte (Admin Test) de ${chatId}: ${msg.body}`);
            await axios.post(`${BRAIN_API_URL}/api/messages/incoming`, {
                phone_number: chatId,
                text: msg.body
            });
        } catch (error) {
            console.error('Error procesando mensaje de cliente:', error.message);
        }
    }
});

// ─── Manejo de mensajes de grupos ──────────────────────────────────────────────
async function handleGroupMessage(msg, groupNameParam = null) {
    try {
        const chat = await msg.getChat();
        const groupName = groupNameParam || chat.name || '';
        const groupId = msg.from; // formato: xxxxxxxxxx-xxxxxxxxxx@g.us

        // Excluir grupo de agendamientos
        if (groupName.trim().toLowerCase() === EXCLUDED_GROUP) return;

        // Ignorar mensajes propios del bot (no son parte del soporte)
        if (msg.fromMe) return;

        // Resolver el número/nombre del autor
        const contact = await msg.getContact();
        const authorNum = contact.number || msg.author || 'desconocido';
        const authorName = contact.pushname || contact.name || authorNum;

        // Inicializar buffer si es la primera vez que vemos este grupo
        if (!groupBuffers[groupId]) {
            groupBuffers[groupId] = {
                messages: [],
                groupName: groupName,
                timer: null
            };
            scheduleFlushTimer(groupId);
            console.log(`📂 Nuevo grupo en buffer: "${groupName}" (${groupId})`);
        }

        // Agregar mensaje al buffer
        groupBuffers[groupId].messages.push({
            author: authorName,
            phone: authorNum,
            timestamp: new Date(msg.timestamp * 1000).toISOString(),
            body: msg.body
        });

        const count = groupBuffers[groupId].messages.length;
        console.log(`📩 [${groupName}] ${count}/${FLUSH_BATCH} — ${authorName}: ${msg.body.substring(0, 60)}...`);

        // Flush si alcanzamos el umbral de mensajes
        if (count >= FLUSH_BATCH) {
            console.log(`🚀 Umbral de ${FLUSH_BATCH} mensajes alcanzado en "${groupName}". Enviando al brain...`);
            await flushGroup(groupId);
        }
    } catch (error) {
        console.error('Error procesando mensaje de grupo:', error.message);
    }
}

// ─── Programar flush diario para un grupo ──────────────────────────────────────
function scheduleFlushTimer(groupId) {
    if (groupBuffers[groupId]?.timer) {
        clearTimeout(groupBuffers[groupId].timer);
    }
    const ms = FLUSH_HOURS * 60 * 60 * 1000;
    groupBuffers[groupId].timer = setTimeout(async () => {
        const buf = groupBuffers[groupId];
        if (buf && buf.messages.length > 0) {
            console.log(`⏰ Flush diario para "${buf.groupName}" (${buf.messages.length} mensajes acumulados)`);
            await flushGroup(groupId);
        } else {
            // Reprogramar si no hay mensajes
            scheduleFlushTimer(groupId);
        }
    }, ms);
}

// ─── Enviar buffer al brain y limpiar ──────────────────────────────────────────
async function flushGroup(groupId) {
    const buf = groupBuffers[groupId];
    if (!buf || buf.messages.length === 0) {
        console.log(`⚠️  Buffer vacío para ${groupId}, skip.`);
        return;
    }

    const payload = {
        group_id: groupId,
        group_name: buf.groupName,
        messages: [...buf.messages]  // copia para no mutar
    };

    try {
        await axios.post(`${BRAIN_API_URL}/api/ingest/group-batch`, payload);
        console.log(`✅ Lote de ${payload.messages.length} mensajes enviado al brain desde "${buf.groupName}"`);
        // Limpiar buffer y reprogramar timer
        groupBuffers[groupId].messages = [];
        scheduleFlushTimer(groupId);
    } catch (error) {
        console.error(`❌ Error enviando lote al brain para "${buf.groupName}":`, error.message);
        // Reprogramar igualmente para no perder el timer
        scheduleFlushTimer(groupId);
    }
}

// ─── Manejo de decisiones del admin via WhatsApp ───────────────────────────────
async function handleAdminDecision(text) {
    const upper = text.toUpperCase();

    // Identificar tipo de respuesta
    let action = null;
    let editedContent = null;

    if (upper.startsWith('APROBAR')) {
        action = 'approve';
    } else if (upper.startsWith('RECHAZAR')) {
        action = 'reject';
    } else if (upper.startsWith('EDITAR:')) {
        action = 'edit';
        editedContent = text.substring('EDITAR:'.length).trim();
    } else {
        // No es una decisión de pipeline — retornar false para que vaya al chatbot
        return false;
    }

    console.log(`🔔 Decisión del admin detectada: ${action}`);

    try {
        await axios.post(`${BRAIN_API_URL}/api/ingest/decision`, {
            action,
            edited_content: editedContent || null
        });
        console.log(`✅ Decisión "${action}" enviada al brain`);
        return true;
    } catch (error) {
        console.error('❌ Error enviando decisión al brain:', error.message);
        return true; // Se manejó como admin, pero falló
    }
}

client.initialize();
console.log('⏳ Iniciando cliente de WhatsApp... (esto puede tomar unos segundos)');

// ─── API REST del servicio ─────────────────────────────────────────────────────

// Endpoint para enviar mensajes desde el brain-service
app.post('/api/whatsapp/send', async (req, res) => {
    const { to, text } = req.body;
    if (!to || !text) {
        return res.status(400).json({ error: "Faltan los parámetros 'to' o 'text'." });
    }
    try {
        // En whatsapp-web.js, los números deben estar en formato 'xxxxxxxxxxxx@c.us' o '@g.us'
        const chatId = (to.includes('@c.us') || to.includes('@g.us')) ? to : `${to}@c.us`;
        await client.sendMessage(chatId, text);
        console.log(`📤 Mensaje enviado a ${chatId}`);
        res.json({ success: true });
    } catch (error) {
        console.error('Error enviando mensaje:', error);
        res.status(500).json({ error: error.message });
    }
});

// Endpoint: Escaneo Histórico Masivo (Initial Seed)
app.get('/api/ingest/historical-scan', async (req, res) => {
    try {
        const limitStr = req.query.limit || '100';
        const limit = parseInt(limitStr, 10);
        console.log(`\n🔍 INICIANDO ESCANEO HISTÓRICO (Límite por grupo: ${limit} msgs)`);
        
        const chats = await client.getChats();
        const groups = chats.filter(c => c.isGroup);
        let totalSent = 0;

        for (const group of groups) {
            const groupName = group.name || '';
            
            // Excluir grupos innecesarios
            if (groupName.trim().toLowerCase() === EXCLUDED_GROUP) {
                console.log(`⏭️  Saltando grupo excluido: ${groupName}`);
                continue;
            }

            console.log(`📥 Extrayendo historial de: ${groupName}...`);
            const msgs = await group.fetchMessages({ limit });
            
            // Filtrar mensajes que nos sirven (texto, de otros usuarios)
            const validMsgs = msgs.filter(m => !m.fromMe && m.type === 'chat' && m.body.trim().length > 0);
            
            if (validMsgs.length === 0) continue;

            const mapped = [];
            for (const m of validMsgs) {
                const contact = await m.getContact();
                mapped.push({
                    author: contact.pushname || contact.name || m.author || 'desconocido',
                    phone: contact.number || m.author,
                    timestamp: new Date(m.timestamp * 1000).toISOString(),
                    body: m.body
                });
            }

            // Dividir en bloques de FLUSH_BATCH
            for (let i = 0; i < mapped.length; i += FLUSH_BATCH) {
                const chunk = mapped.slice(i, i + FLUSH_BATCH);
                const payload = {
                    group_id: group.id._serialized,
                    group_name: groupName,
                    messages: chunk,
                    auto_approve: true // IMPORTANTE: Se aprueban y vectorizan solos
                };
                
                // Enviar al brain secuencialmente
                await axios.post(`${BRAIN_API_URL}/api/ingest/group-batch`, payload);
                console.log(`🚀 Histórico: Enviado bloque de ${chunk.length} mensajes desde '${groupName}' con auto-approve.`);
                totalSent += chunk.length;
                
                // Pequeño delay para no saturar al brain-service
                await new Promise(r => setTimeout(r, 1000));
            }
        }
        console.log(`✅ ESCANEO HISTÓRICO COMPLETADO. Total escaneados: ${totalSent}`);
        res.json({ success: true, total_messages_sent: totalSent });

    } catch (error) {
        console.error('❌ Error en escaneo histórico:', error);
        res.status(500).json({ error: error.message });
    }
});

// Endpoint para forzar flush manual de un grupo
app.post('/api/ingest/flush/:groupId', async (req, res) => {
    const groupId = decodeURIComponent(req.params.groupId);
    if (!groupBuffers[groupId]) {
        return res.status(404).json({ error: `Grupo ${groupId} no encontrado en el buffer.` });
    }
    const count = groupBuffers[groupId].messages.length;
    await flushGroup(groupId);
    res.json({ success: true, flushed_messages: count, group_name: groupBuffers[groupId]?.groupName });
});

// Status del buffer de todos los grupos
app.get('/api/ingest/status', (req, res) => {
    const status = Object.entries(groupBuffers).map(([id, buf]) => ({
        group_id: id,
        group_name: buf.groupName,
        buffered: buf.messages.length,
        next_flush: `cada ${FLUSH_HOURS}h o al llegar a ${FLUSH_BATCH} mensajes`
    }));
    res.json({ groups: status });
});

app.listen(PORT, () => {
    console.log(`🚀 Servicio WhatsApp corriendo en puerto ${PORT}`);
});

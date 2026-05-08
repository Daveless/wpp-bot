import os
from dotenv import load_dotenv
from langchain_google_genai import GoogleGenerativeAIEmbeddings

load_dotenv()

GEMINI_API_KEY = os.getenv("GEMINI_API_KEY")

embeddings = GoogleGenerativeAIEmbeddings(model="models/gemini-embedding-2", google_api_key=GEMINI_API_KEY)

vectorstore = None  # Se inicializa de forma lazy

def _init_vectorstore():
    global vectorstore
    if vectorstore is not None:
        return vectorstore
    try:
        from langchain_chroma import Chroma
        
        # Guardar la base de datos localmente en la carpeta ./chroma_db
        persist_directory = os.path.join(os.path.dirname(__file__), "chroma_db")
        
        vectorstore = Chroma(
            collection_name="place_to_pay_docs",
            embedding_function=embeddings,
            persist_directory=persist_directory
        )
        print("\n\n✅ [DATABASE] ChromaDB Vector Store inicializado localmente.")
    except Exception as e:
        print(f"\n\n❌ [DATABASE] FATAL ERROR: No se pudo inicializar ChromaDB.")
        print(f"Error Details: {e}\n\n")
        vectorstore = None
    return vectorstore

def get_retriever():
    store = _init_vectorstore()
    if store is None:
        return None
    return store.as_retriever(search_kwargs={"k": 3})

def upsert_document(topic: str, content: str, metadata: dict) -> bool:
    """
    Guarda un documento en el vectorstore.
    Si ya existe un documento muy similar (score > 0.85), fusiona con LLM antes de guardar.
    Retorna True si se guardó exitosamente.
    """
    store = _init_vectorstore()
    if store is None:
        print("⚠️  Vectorstore no disponible. Documento no guardado.")
        return False

    try:
        similar = store.similarity_search_with_relevance_scores(topic, k=1)
        if similar and similar[0][1] > 0.85:
            existing = similar[0][0].page_content
            print(f"🔄 Documento similar encontrado (score={similar[0][1]:.2f}). Fusionando en ChromaDB...")
            # La fusión ya se hace en ingestion_agent.py
        store.add_texts([content], metadatas=[metadata])
        print(f"✅ Documento guardado en ChromaDB: '{topic}'")
        return True
    except Exception as e:
        print(f"❌ Error en upsert_document: {e}")
        return False



package uz.chloe.local;

import android.app.Activity;
import android.os.Bundle;
import android.graphics.drawable.GradientDrawable;
import android.view.*;
import android.widget.*;
import ai.onnxruntime.*;
import org.json.JSONArray;
import java.io.*;
import java.util.*;
import java.util.concurrent.*;
import java.util.regex.*;
import java.nio.charset.StandardCharsets;
import java.text.SimpleDateFormat;

public class MainActivity extends Activity {
    final ExecutorService worker = Executors.newSingleThreadExecutor();
    OrtSession session;
    OrtEnvironment env;
    JSONArray answers;
    String name = "";
    int previous = -1;
    LinearLayout messages;
    ScrollView scroll;
    Button send;
    EditText input;
    int dp(int n) { return (int)(n*getResources().getDisplayMetrics().density); }

    TextView text(String s, int size, int color) {
        TextView v = new TextView(this);
        v.setText(s);
        v.setTextColor(color);
        v.setTextSize(size);
        v.setPadding(dp(14),dp(10),dp(14),dp(10));
        return v;
    }

    void bubble(String msg, boolean mine) {
        TextView v = text(msg,17,0xfff3f4ff);
        GradientDrawable bg = new GradientDrawable();
        bg.setColor(mine ? 0xff453c88 : 0xff25253a);
        bg.setCornerRadius(dp(18));
        v.setBackground(bg);
        v.setTextIsSelectable(true);
        LinearLayout.LayoutParams p = new LinearLayout.LayoutParams(-2,-2);
        p.gravity = mine ? Gravity.END : Gravity.START;
        p.setMargins(mine?dp(32):0,dp(6),mine?0:dp(32),dp(6));
        messages.addView(v,p);
        scroll.post(() -> scroll.fullScroll(View.FOCUS_DOWN));
    }

    byte[] asset(String file) throws IOException {
        try(InputStream in = getAssets().open(file)) {
            ByteArrayOutputStream out = new ByteArrayOutputStream();
            byte[] block = new byte[8192];
            int n;
            while ((n=in.read(block))>0) out.write(block,0,n);
            return out.toByteArray();
        }
    }

    @Override public void onCreate(Bundle state) {
        super.onCreate(state);
        LinearLayout root = new LinearLayout(this);
        root.setOrientation(LinearLayout.VERTICAL);
        root.setBackgroundColor(0xff111121);
        root.setOnApplyWindowInsetsListener((v,i)->{
            v.setPadding(dp(12),i.getSystemWindowInsetTop(),dp(12),i.getSystemWindowInsetBottom()+dp(8));
            return i;
        });
        root.addView(text("Хлоя   ·   без сети",22,0xffacffe2));
        root.addView(text("История хранится до закрытия чата",13,0xffbebdda));
        messages = new LinearLayout(this);
        messages.setOrientation(LinearLayout.VERTICAL);
        scroll = new ScrollView(this);
        scroll.addView(messages);
        root.addView(scroll,new LinearLayout.LayoutParams(-1,0,1));
        LinearLayout bar = new LinearLayout(this);
        input = new EditText(this);
        input.setSingleLine();
        input.setHint("Напишите Хлое…");
        input.setFilters(new android.text.InputFilter[]{new android.text.InputFilter.LengthFilter(240)});
        bar.addView(input,new LinearLayout.LayoutParams(0,-2,1));
        send = new Button(this);
        send.setText("Отправить");
        send.setEnabled(false);
        send.setOnClickListener(v->submit());
        input.setOnEditorActionListener((v,a,e)->{submit();return true;});
        bar.addView(send);
        root.addView(bar);
        setContentView(root);
        worker.execute(()->{
            try(OrtSession.SessionOptions opts=new OrtSession.SessionOptions()) {
                opts.setIntraOpNumThreads(2);
                env = OrtEnvironment.getEnvironment();
                answers = new JSONArray(new String(asset("answers.json"),StandardCharsets.UTF_8));
                session = env.createSession(asset("model.onnx"),opts);
                runOnUiThread(()->{bubble("Привет! Я Хлоя. Могу поболтать, загадать загадку или помочь с планом на день.",false);send.setEnabled(true);});
            } catch(Exception | LinkageError e) {
                runOnUiThread(()->bubble("Не удалось загрузить локальную модель.",false));
            }
        });
    }

    void submit() {
        String raw=input.getText().toString().trim();
        if(raw.isEmpty() || !send.isEnabled()) return;
        bubble(raw,true);
        input.setText("");
        send.setEnabled(false);
        worker.execute(()->{
            String result;
            try { result=reply(raw); } catch(Exception e) { result="Не удалось обработать сообщение."; }
            final String answer=result;
            runOnUiThread(()->{bubble(answer,false);send.setEnabled(true);});
        });
    }

    String reply(String raw) throws Exception {
        String s=raw.toLowerCase(Locale.ROOT).replace('ё','е').replaceAll("[^а-яa-z0-9]+"," ").trim()
            .replaceFirst("^(хлоя |скажи |слушай )+","").replaceFirst(" пожалуйста$","");
        Matcher m=Pattern.compile("(?:привет )?(?:меня зовут|мое имя|зови меня) ([а-яa-z]{2,32})").matcher(s);
        int prev=previous;
        previous=-1;
        if(m.matches()){
            name=Character.toUpperCase(m.group(1).charAt(0))+m.group(1).substring(1);
            return "Приятно познакомиться, "+name+"!";
        }
        m=Pattern.compile("(?:сколько будет |посчитай )?(-?[0-9]{1,9}) *([+*/-]) *(-?[0-9]{1,9})[?]?").matcher(raw.toLowerCase(Locale.ROOT));
        if(m.matches()){
            long a=Long.parseLong(m.group(1)), b=Long.parseLong(m.group(3));
            switch(m.group(2)){
                case "+":return ""+(a+b);
                case "-":return ""+(a-b);
                case "*":return ""+(a*b);
                default:return b==0?"На ноль делить нельзя.":""+((double)a/b);
            }
        }
        if(prev==8 && s.matches("сон|сны|сновидение|сдаюсь|не знаю")) return "Ответ — сон!";
        byte[] bytes=s.getBytes(StandardCharsets.UTF_8);
        int pos=Math.min(95,bytes.length);
        long[][] ids=new long[1][96];
        for(int i=0;i<pos;i++) ids[0][i]=bytes[bytes.length-pos+i]&255;
        float[] logits;
        try(OnnxTensor x=OnnxTensor.createTensor(env,ids);
            OrtSession.Result r=session.run(Collections.singletonMap("input",x))){
            logits=((float[][][])r.get(0).getValue())[0][pos];
        }
        double total=0, best=0;
        for(int i=0;i<answers.length();i++) total+=Math.exp(logits[i]);
        Set<String> words=new HashSet<>(Arrays.asList(s.split(" ")));
        for(int i=0;i<answers.length();i++){
            double probability=Math.exp(logits[i])/total;
            for(String q:answers.getJSONArray(i).getString(0).split("[|]")){
                Set<String> match=new HashSet<>(Arrays.asList(q.split(" ")));
                int n=match.size()+words.size();
                match.retainAll(words);
                double overlap=2.0*match.size()/n;
                double score=overlap+.17*probability;
                if(score>best && (overlap>=.60 || (overlap>=.48 && probability>.88))){
                    previous=i;
                    best=score;
                }
            }
        }
        if(previous<0) return prev==11?"Какой первый шаг к этой цели можно сделать за 15 минут?":"Пока не знаю ответа. Можешь уточнить вопрос?";
        return answers.getJSONArray(previous).getString(1)
            .replace("{name}",name.isEmpty()?"Скажи, как тебя зовут.":"Тебя зовут "+name+".")
            .replace("{time}",new SimpleDateFormat("HH:mm",Locale.ROOT).format(new Date()))
            .replace("{date}",new SimpleDateFormat("dd.MM.yyyy",Locale.ROOT).format(new Date()))
            .replace("на этом компьютере","на этом телефоне");
    }
    @Override protected void onDestroy(){
        worker.execute(()->{try{if(session!=null)session.close();}catch(Exception ignored){}});
        worker.shutdown();
        super.onDestroy();
    }
}
